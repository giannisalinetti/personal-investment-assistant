"""Advisor building blocks: ticker resolution, assess→decide for one ticker, agent tools.

The verdict branch and the ``get_action_call`` tool share :func:`verdict_for`, which runs
the same assess subgraph, news scoring and ``decide()`` as the Monitor, so an Advisor
verdict always matches the dashboard for the same inputs.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from typing import Literal

import yfinance as yf
from langchain_core.tools import BaseTool, tool

from pia.advisor_scan import available_sectors, run_indicator_scan
from pia.config import AssetClass, WatchlistEntry, load_watchlist, settings
from pia.decide import decide
from pia.graphs.assess import assess
from pia.graphs.news import collect_headlines, score_news
from pia.models import ActionCall, Evidence
from pia.tools.allocation_tool import compute_allocation
from pia.tools.analysts import fetch_analyst_view
from pia.tools.news_fetcher import fetch_ticker_headlines, filter_relevant_articles
from pia.tools.performance_tool import get_performance, rank_performance
from pia.tools.quote_tool import get_quote
from pia.tools.risk_tool import get_risk
from pia.tools.yfinance_tool import yahoo_ticker_candidates

logger = logging.getLogger(__name__)

# Yahoo quoteType -> PIA asset class (anything else is treated as a stock).
_QUOTE_TYPES: dict[str, AssetClass] = {"ETF": "etf", "MUTUALFUND": "etf", "FUTURE": "etc"}


# ---------------------------------------------------------------- ticker resolution
def find_on_watchlist(ticker: str, watchlist: list[WatchlistEntry]) -> WatchlistEntry | None:
    """Match a ticker against the watchlist, also by bare symbol (ASML → ASML.AS)."""
    key = ticker.strip().upper()
    for entry in watchlist:
        if entry.ticker.upper() == key:
            return entry
    for entry in watchlist:
        if entry.ticker.upper().split(".", 1)[0] == key:
            return entry
    return None


def _lookup_sync(ticker: str) -> WatchlistEntry | None:
    """Name and asset class from Yahoo for a symbol that is not on the watchlist."""
    for candidate in yahoo_ticker_candidates(ticker):
        try:
            info = yf.Ticker(candidate).info or {}
        except Exception:
            logger.debug("Yahoo lookup failed for %s", candidate, exc_info=True)
            continue
        quote_type = str(info.get("quoteType") or "").upper()
        if not quote_type or quote_type == "NONE":
            continue
        name = str(info.get("shortName") or info.get("longName") or candidate).strip()
        return WatchlistEntry(
            ticker=candidate.upper(),
            name=name,
            asset_class=_QUOTE_TYPES.get(quote_type, "stock"),
        )
    return None


async def resolve_entries(tickers: list[str], watchlist: list[WatchlistEntry]) -> list[WatchlistEntry]:
    """Watchlist entries first; unknown symbols are looked up on Yahoo (dropped if unknown)."""
    out: list[WatchlistEntry] = []
    for ticker in dict.fromkeys(t.strip().upper() for t in tickers if t.strip()):
        entry = find_on_watchlist(ticker, watchlist) or await asyncio.to_thread(_lookup_sync, ticker)
        if entry is None:
            logger.info("Advisor: could not resolve ticker %s", ticker)
        elif all(e.ticker != entry.ticker for e in out):
            out.append(entry)
    return out


# ---------------------------------------------------------------- assess → decide
@dataclass
class Verdict:
    entry: WatchlistEntry
    call: ActionCall | None = None
    evidence: Evidence | None = None
    headlines: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


async def verdict_for(entry: WatchlistEntry) -> Verdict:
    """Same pipeline as one Monitor ticker: assess ∥ headlines → news score → decide()."""
    (evidence, error), (headlines, news_errors) = await asyncio.gather(
        assess(entry), collect_headlines([entry])
    )
    verdict = Verdict(entry=entry, headlines=headlines.get(entry.ticker, []), errors=list(news_errors))
    if error:
        verdict.errors.append(error)
    if evidence is None:
        return verdict
    if headlines:
        news, score_errors = await score_news(headlines, [entry])
        verdict.errors.extend(score_errors)
        if entry.ticker in news:
            evidence = evidence.model_copy(update={"news": news[entry.ticker]})
    verdict.evidence = evidence
    verdict.call = decide(evidence)
    return verdict


# ---------------------------------------------------------------- agent tools
@tool
async def get_action_call(ticker: str) -> str:
    """PIA's deterministic BUY/HOLD/TRIM/SELL call for any ticker (same engine as the Monitor).

    Returns action, confidence, price, analyst target, ATR stop and reasons as JSON.
    Use it when the user asks what to do with a specific instrument inside a broader question.
    """
    entries = await resolve_entries([ticker], load_watchlist())
    if not entries:
        return json.dumps({"ticker": ticker.upper(), "error": "unknown ticker"})
    verdict = await verdict_for(entries[0])
    if verdict.call is None:
        return json.dumps({"ticker": entries[0].ticker, "error": "; ".join(verdict.errors) or "no data"})
    return verdict.call.model_dump_json()


@tool
async def get_analysts(ticker: str) -> str:
    """Sell-side analyst consensus for a stock: rating counts, mean/low/high price target,
    upgrades and downgrades in the last 30 days. Not available for ETFs/ETCs. Returns JSON."""
    entry = find_on_watchlist(ticker, load_watchlist())
    symbol = entry.ticker if entry else ticker.strip().upper()
    asset_class: AssetClass = entry.asset_class if entry else "stock"
    view = await fetch_analyst_view(symbol, asset_class)
    if view is None:
        return json.dumps({"ticker": symbol, "error": "no analyst coverage"})
    return json.dumps({"ticker": symbol, **view.model_dump()})


@tool
async def get_news(ticker: str) -> str:
    """Fresh headlines (Google News, last ADVISOR_NEWS_WINDOW_HOURS hours) for one ticker:
    title, source, published time and link. Cite these for 'what is the news on X'."""
    entry = find_on_watchlist(ticker, load_watchlist())
    symbol = entry.ticker if entry else ticker.strip().upper()
    name = entry.name if entry else symbol
    articles, errors = await fetch_ticker_headlines(
        symbol,
        name,
        window_hours=settings.ADVISOR_NEWS_WINDOW_HOURS,
        limit=settings.ADVISOR_NEWS_HEADLINES_PER_TICKER * 3,
        asset_class=entry.asset_class if entry else None,
    )
    relevant = filter_relevant_articles(articles, ticker=symbol, company_name=name)
    rows = [
        {k: a.get(k) for k in ("title", "source", "published", "link")}
        for a in relevant[: settings.ADVISOR_NEWS_HEADLINES_PER_TICKER]
    ]
    return json.dumps({"ticker": symbol, "headlines": rows, "errors": errors}, ensure_ascii=False)


@tool
async def scan_indicators(
    metric: Literal["rsi", "macd", "ema_spread"] = "rsi",
    direction: Literal["highest", "lowest"] = "highest",
    scope: Literal["watchlist", "sector", "broad"] = "broad",
    sector: str | None = None,
) -> str:
    """Rank many tickers by a technical indicator computed from live daily prices.

    Use for "which stock has the lowest RSI", "most overbought tech names", "find similar
    setups". metric: rsi | macd (histogram) | ema_spread (EMA20 vs EMA50 %).
    scope: watchlist, sector (pass sector, e.g. tech/energy/finance/healthcare) or broad
    (reference universe). Cite exact_leader and ranking values only. Returns JSON.
    """
    result = await run_indicator_scan(
        load_watchlist(), metric=metric, direction=direction, scope=scope, sector=sector
    )
    if result is None:
        return json.dumps({"error": "no tickers could be scanned", "sectors": available_sectors()})
    return json.dumps(result.to_prompt_dict(), ensure_ascii=False)


TOOLS: list[BaseTool] = [
    get_action_call,
    get_quote,
    get_performance,
    rank_performance,
    get_risk,
    compute_allocation,
    get_analysts,
    get_news,
    scan_indicators,
]

TOOL_STATUS = {
    "get_action_call": "Assessing {ticker}",
    "get_quote": "Fetching a quote for {ticker}",
    "get_performance": "Computing returns for {ticker}",
    "rank_performance": "Ranking performance",
    "get_risk": "Computing risk for {ticker}",
    "compute_allocation": "Computing the allocation",
    "get_analysts": "Reading analyst consensus for {ticker}",
    "get_news": "Fetching headlines for {ticker}",
    "scan_indicators": "Scanning indicators",
}
