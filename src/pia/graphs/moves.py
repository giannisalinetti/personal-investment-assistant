"""Explain a notable price move: which news most likely drove it.

    START → news   ┐
          → market ┴→ rank → explain (LLM) → END

- news: Google News search limited to the move's sessions (previous close .. move day);
- market: benchmark return that day and the beta-adjusted excess move;
- rank: deterministic relevance ranking of the headlines;
- explain: one structured LLM call -> a short "likely driver" citing headlines, or null.

Correlation, not causation: the driver is phrased as "likely" by the UI, and the
model is told to return null when no headline plausibly explains the move.
"""

from __future__ import annotations

import logging
import operator
import re
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal, TypedDict

import pandas as pd
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from pia import store
from pia.config import WatchlistEntry
from pia.llm import get_llm, structured
from pia.tools.news_fetcher import dated_google_news_feed, fetch_feed, short_company_name
from pia.tools.yfinance_tool import cached_history

logger = logging.getLogger(__name__)

BENCHMARKS: dict[str, tuple[str, str]] = {
    # listing suffix -> (benchmark symbol, display name)
    "": ("^GSPC", "S&P 500"),
    ".DE": ("^GDAXI", "DAX"),
    ".AS": ("^AEX", "AEX"),
    ".L": ("^FTSE", "FTSE 100"),
    ".PA": ("^FCHI", "CAC 40"),
}
BETA_WINDOW = 252
BETA_MIN_OBS = 60
STOCK_SPECIFIC_SHARE = 2 / 3
LLM_HEADLINES = 8
SHOWN_HEADLINES = 3
FRESH_DAYS = 3  # explanations of moves younger than this are refreshed
FRESH_TTL = timedelta(hours=6)

_CATALYST = re.compile(
    r"\b(shares?|stocks?|jumps?|soar\w*|surg\w*|rall\w*|climb\w*|gain\w*|rockets?|plung\w*|tumbl\w*|"
    r"slid\w*|slump\w*|fall\w*|fell|drops?|sink\w*|sank|earnings|results|guidance|forecast|outlook|"
    r"revenue|profit|upgrades?|downgrades?|acqui\w*|merger|deal|buyback|dividend|fda|approv\w*|"
    r"lawsuit|probe|antitrust|ceo|layoffs?|record)\b|%",
    re.IGNORECASE,
)
_EARNINGS = re.compile(r"\b(earnings|results|quarter(ly)?|Q[1-4]|fiscal|EPS|profit)\b", re.IGNORECASE)


class MoveExplanation(BaseModel):
    driver: str | None = Field(
        default=None,
        description="Most likely driver in at most 15 words, only from the headlines; null if none plausibly explains it",
    )
    headline_ids: list[int] = Field(
        default_factory=list, description="Numbers of the supporting headlines (max 3)"
    )


class MoveState(TypedDict, total=False):
    entry: WatchlistEntry
    day: str
    prev_day: str
    pct: float
    frame: pd.DataFrame
    headlines: list[dict]
    market: dict | None
    ranked: list[dict]
    driver: str | None
    driver_status: Literal["ok", "none", "unavailable"]
    cited: list[int]
    errors: Annotated[list[str], operator.add]


# ---------------------------------------------------------------- pure helpers


def benchmark_for(ticker: str) -> tuple[str, str]:
    suffix = "." + ticker.rsplit(".", 1)[1].upper() if "." in ticker else ""
    return BENCHMARKS.get(suffix, BENCHMARKS[""])


def market_context(frame: pd.DataFrame, bench: pd.DataFrame, day: str) -> dict | None:
    """Benchmark move on ``day``, beta (prior year) and the beta-adjusted excess move."""
    returns = pd.concat(
        {
            "r": frame["close"].astype(float).pct_change() * 100,
            "m": bench["close"].astype(float).pct_change() * 100,
        },
        axis=1,
    )
    returns.index = pd.Index([idx.strftime("%Y-%m-%d") for idx in returns.index])
    returns = returns[~returns.index.duplicated()].dropna()
    if day not in returns.index:
        return None  # benchmark closed that day
    prior = returns[returns.index < day].tail(BETA_WINDOW)
    beta = 1.0
    if len(prior) >= BETA_MIN_OBS and prior["m"].var() > 0:
        beta = float(min(2.0, max(0.0, prior["r"].cov(prior["m"]) / prior["m"].var())))
    r, m = float(returns.at[day, "r"]), float(returns.at[day, "m"])
    excess = r - beta * m
    return {
        "pct": round(m, 2),
        "beta": round(beta, 2),
        "excess_pct": round(excess, 2),
        "label": "stock-specific" if abs(excess) >= STOCK_SPECIFIC_SHARE * abs(r) else "mostly market-wide",
    }


def _mentions(entry: WatchlistEntry) -> list[str]:
    base = entry.ticker.split(".")[0]
    terms = [base.lower()]
    name = short_company_name(entry.name)
    if name and name.lower() != base.lower():
        terms.append(name.lower())
    return terms


def rank_headlines(headlines: list[dict], entry: WatchlistEntry, prev_day: str, day: str) -> list[dict]:
    """Most relevant first: names the company, uses price/catalyst words, published in the move window."""
    mentions = _mentions(entry)

    def score(article: dict) -> int:
        title = article.get("title") or ""
        lowered = title.lower()
        points = 3 if any(re.search(rf"\b{re.escape(m)}\b", lowered) for m in mentions) else 0
        points += min(3, len(_CATALYST.findall(title)))
        published = (article.get("published") or "")[:10]
        points += 1 if prev_day <= published <= day else 0
        return points

    seen: set[str] = set()
    unique = []
    for article in headlines:
        key = (article.get("title") or "").lower()
        if key and key not in seen:
            seen.add(key)
            unique.append(article)
    return sorted(unique, key=score, reverse=True)  # stable: feed order breaks ties


def earnings_related(headlines: list[dict], entry: WatchlistEntry, *, min_hits: int = 1) -> bool:
    """True when at least ``min_hits`` headlines name the company and talk about results."""
    mentions = _mentions(entry)
    hits = sum(
        1
        for h in headlines
        if _EARNINGS.search(h.get("title") or "")
        and any(m in (h.get("title") or "").lower() for m in mentions)
    )
    return hits >= min_hits


def _prompt(state: MoveState) -> str:
    entry = state["entry"]
    market = state.get("market")
    lines = [
        f"{entry.ticker} ({entry.name or entry.ticker}) moved {state['pct']:+.1f}% on {state['day']} "
        f"(versus the close of {state['prev_day']}).",
    ]
    if market:
        lines.append(
            f"Its benchmark moved {market['pct']:+.1f}% that day; beta-adjusted the move is "
            f"{market['excess_pct']:+.1f}% ({market['label']})."
        )
    lines += ["", "Headlines published around the move, numbered:"]
    for i, article in enumerate(state["ranked"][:LLM_HEADLINES], 1):
        published = (article.get("published") or "")[:10]
        lines.append(f"{i}. [{published}] {article.get('title')} — {article.get('source') or ''}")
    lines += [
        "",
        "Identify the most likely driver of this move using ONLY facts stated in these headlines.",
        "- driver: at most 15 words, plain and factual, no advice. Return null if no headline plausibly"
        " explains a move of this size and direction (unrelated news, or a market-wide move).",
        "- headline_ids: numbers of the headlines that support the driver (max 3); empty when driver is null.",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- nodes


async def news_node(state: MoveState) -> dict:
    entry = state["entry"]
    terms = [entry.ticker.split(".")[0]]
    if name := short_company_name(entry.name):
        terms.append(f'"{name}"')
    url = dated_google_news_feed(
        terms, date.fromisoformat(state["prev_day"]), date.fromisoformat(state["day"])
    )
    try:
        return {"headlines": await fetch_feed(url, window_hours=None)}
    except Exception as exc:
        logger.warning("Move news fetch failed for %s %s: %s", entry.ticker, state["day"], exc)
        return {"headlines": [], "errors": [f"News search failed ({exc})"]}


async def market_node(state: MoveState) -> dict:
    symbol, name = benchmark_for(state["entry"].ticker)
    try:
        bench = await cached_history(symbol)
    except Exception as exc:
        return {"market": None, "errors": [f"Benchmark {symbol} unavailable ({exc})"]}
    if bench is None or bench.empty:
        return {"market": None}
    context = market_context(state["frame"], bench, state["day"])
    return {"market": context | {"symbol": symbol, "name": name} if context else None}


def rank_node(state: MoveState) -> dict:
    return {
        "ranked": rank_headlines(
            state.get("headlines") or [], state["entry"], state["prev_day"], state["day"]
        )
    }


async def explain_node(state: MoveState) -> dict:
    ranked = state.get("ranked") or []
    if not ranked:
        return {"driver": None, "driver_status": "none", "cited": []}
    try:
        llm = structured(get_llm(temperature=0.0), MoveExplanation)
        result = await llm.ainvoke(_prompt(state))
    except Exception as exc:
        logger.warning("Move explanation failed for %s: %s", state["entry"].ticker, exc)
        return {
            "driver": None,
            "driver_status": "unavailable",
            "cited": [],
            "errors": [f"LLM unavailable ({exc})"],
        }
    explanation = result if isinstance(result, MoveExplanation) else MoveExplanation()
    driver = (explanation.driver or "").strip() or None
    limit = min(LLM_HEADLINES, len(ranked))
    cited = [i - 1 for i in explanation.headline_ids if 1 <= i <= limit][:SHOWN_HEADLINES] if driver else []
    return {"driver": driver, "driver_status": "ok" if driver else "none", "cited": cited}


def build_graph() -> Any:
    graph = StateGraph(MoveState)
    graph.add_node("news", news_node)
    graph.add_node("market", market_node)
    graph.add_node("rank", rank_node)
    graph.add_node("explain", explain_node)
    graph.add_edge(START, "news")
    graph.add_edge(START, "market")
    graph.add_edge(["news", "market"], "rank")
    graph.add_edge("rank", "explain")
    graph.add_edge("explain", END)
    # Never inherit a caller's checkpointer (e.g. when run inside the Advisor graph).
    return graph.compile(checkpointer=False)


_graph = build_graph()


def _payload(state: MoveState) -> dict:
    ranked = state.get("ranked") or []
    cited = state.get("cited") or []
    order = cited + [i for i in range(len(ranked)) if i not in cited]
    shown = [ranked[i] for i in order[:SHOWN_HEADLINES]]
    return {
        "ticker": state["entry"].ticker,
        "day": state["day"],
        "prev_day": state["prev_day"],
        "pct": round(state["pct"], 2),
        "market": state.get("market"),
        # LLM-cited headlines are trusted alone; uncited top headlines need corroboration.
        "earnings": (
            earnings_related([ranked[i] for i in cited], state["entry"])
            if cited
            else earnings_related(ranked[:SHOWN_HEADLINES], state["entry"], min_hits=2)
        ),
        "driver": state.get("driver"),
        "driver_status": state.get("driver_status", "none"),
        "headlines": [{k: h.get(k) for k in ("title", "source", "link", "published")} for h in shown],
    }


def _fresh(day: str, created_at: datetime, now: datetime) -> bool:
    if now.date() - date.fromisoformat(day) > timedelta(days=FRESH_DAYS):
        return True  # settled: news about an old move no longer changes
    return now - created_at < FRESH_TTL


async def explain_move(entry: WatchlistEntry, day: str, pct: float, frame: pd.DataFrame) -> dict:
    """Explanation payload for a detected move (cached in data/pia.db)."""
    now = datetime.now(UTC)
    cached = store.get_move_explanation(entry.ticker, day)
    if cached and _fresh(day, cached[1], now):
        return cached[0]

    days = [idx.strftime("%Y-%m-%d") for idx in frame.index]
    position = days.index(day)
    prev_day = days[position - 1] if position > 0 else day
    state = await _graph.ainvoke(
        {"entry": entry, "day": day, "prev_day": prev_day, "pct": pct, "frame": frame}
    )
    payload = _payload(state)
    if payload["driver_status"] != "unavailable":  # retry LLM failures next time
        store.put_move_explanation(entry.ticker, day, payload)
    return payload
