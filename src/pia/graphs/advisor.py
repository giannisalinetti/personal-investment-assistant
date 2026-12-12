"""Advisor graph: one LangGraph for Telegram /ask /brief, the web chat and the CLI.

    START → route ─┬─ verdict  → assess → write_card ┐
                   ├─ brief    → brief ──────────────┤
                   ├─ why_move → why_move ───────────┼→ guard → END
                   └─ agent    ⇄ tools ──────────────┘

- route: one structured LLM call (intent, tickers, asset-class scope, move date, allocation).
  /brief skips it.
- verdict: the Monitor's own assess → news → decide() per ticker; the LLM only words the
  "why" and "risk" lines, and render.card() prints action and levels from the ActionCall.
- brief: render.digest() of the persisted calls (refreshed first when stale).
- why_move: graphs/moves.explain_move for one ticker and day.
- agent: tool-calling loop for everything else (allocation, rankings, risk, scans, news).
- guard: asset-class scope, stale warning, links footer, length cap.

Conversation turns are checkpointed in data/pia.db (one thread per web session, Telegram
chat or CLI). Graph state holds only plain JSON-able values so checkpoints stay portable.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict
from zoneinfo import ZoneInfo

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    BaseMessage,
    HumanMessage,
    RemoveMessage,
    SystemMessage,
)
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from pydantic import BaseModel, Field

from pia import render, store
from pia.config import ASSET_CLASS_LABELS, AssetClass, WatchlistEntry, load_watchlist, settings
from pia.graphs.advisor_tools import TOOL_STATUS, TOOLS, resolve_entries, verdict_for
from pia.graphs.moves import explain_move
from pia.investor_preferences import format_preferences_block, load_preferences
from pia.llm import get_advisor_llm, structured
from pia.models import ActionCall
from pia.skills import format_skills_block, select_skills
from pia.state_persistence import is_state_stale, load_calls, load_state, stale_state_warning
from pia.telemetry import start_span
from pia.tools.yfinance_tool import cached_history
from pia.web.chart import candidate_moves, daily_returns_pct

logger = logging.getLogger(__name__)

Intent = Literal["verdict", "why_move", "agent", "brief"]

MAX_TOOL_ROUNDS = 8
MAX_ANSWER_CHARS = 6000
MAX_WHY_CHARS = 140
MOVE_LOOKBACK_SESSIONS = 10
LINK_HEADLINES = 3
LINK_QUOTES = 3
BRIEF_LABEL = "/brief"


# ---------------------------------------------------------------- state and schemas
class Route(BaseModel):
    """Router output: what kind of answer the question needs."""

    intent: Literal["verdict", "why_move", "agent"] = Field(
        description=(
            "verdict: should I buy/sell/hold, or what is your view on, one or a few specific "
            "instruments. why_move: why did a specific instrument rise/fall (on a day). "
            "agent: anything else (allocation of capital, rankings, comparisons, returns, risk, "
            "indicator scans, news, general questions)."
        )
    )
    tickers: list[str] = Field(
        default_factory=list,
        description="Yahoo symbols the question is about; map company names to watchlist tickers.",
    )
    asset_class: Literal["stock", "etf", "etc"] | None = Field(
        default=None,
        description="Set only when the question explicitly restricts itself to stocks, ETFs or ETCs.",
    )
    move_date: str | None = Field(
        default=None, description="For why_move: the day of the move as YYYY-MM-DD, if stated."
    )
    allocation: bool = Field(
        default=False,
        description="True when the user asks how to invest, split or position an amount of capital.",
    )


class CardWording(BaseModel):
    why: list[str] = Field(default_factory=list, description="Up to 3 short reasons, each under 15 words.")
    risk: str | None = Field(default=None, description="The main risk in under 15 words, or null.")


def _turn_list(left: list | None, right: list | None) -> list:
    """Per-turn accumulator: ``None`` resets it (each new question starts empty)."""
    if right is None:
        return []
    return [*(left or []), *right]


class AdvisorState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]  # conversation turns only
    mode: Literal["ask", "brief"]
    question: str
    route: dict  # Route.model_dump() plus "intent": "brief"
    entries: list[dict]  # WatchlistEntry.model_dump() for the routed tickers
    verdicts: list[dict]  # {"ticker", "call", "headlines", "errors"}
    scratch: Annotated[list[AnyMessage], _turn_list]  # agent tool loop, current turn only
    answer: str
    links: Annotated[list[dict], _turn_list]  # headlines for the LINKS footer
    errors: Annotated[list[str], _turn_list]


# ---------------------------------------------------------------- helpers
def text_of(content: Any) -> str:
    """Plain text from a message content (str or provider content blocks)."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "".join(parts)
    return str(content)


def _route(state: AdvisorState) -> Route | None:
    raw = state.get("route") or {}
    if raw.get("intent") == "brief":
        return None
    return Route.model_validate(raw) if raw else None


def _entries(state: AdvisorState) -> list[WatchlistEntry]:
    return [WatchlistEntry.model_validate(raw) for raw in state.get("entries") or []]


def prior_turns(messages: Sequence[BaseMessage], limit: int) -> list[BaseMessage]:
    """Last ``limit`` user/assistant messages before the current question."""
    turns: list[BaseMessage] = [m for m in messages if isinstance(m, HumanMessage | AIMessage)]
    return turns[:-1][-limit:] if turns else []


def _watchlist_lines(watchlist: list[WatchlistEntry]) -> str:
    return "\n".join(f"- {e.ticker}: {e.name} [{e.asset_class}]" for e in watchlist) or "(empty)"


def _local(dt: datetime) -> datetime:
    return dt.astimezone(ZoneInfo(settings.TIMEZONE))


# ---------------------------------------------------------------- route
def _router_prompt(question: str, watchlist: list[WatchlistEntry], history: list[BaseMessage]) -> str:
    recent = "\n".join(f"{m.type.upper()}: {text_of(m.content)[:300]}" for m in history[-2:])
    return (
        "Classify the user's question for a personal investment assistant and extract its targets.\n"
        f"Today is {datetime.now(UTC):%Y-%m-%d}.\n\n"
        f"Watchlist (ticker: name [class]):\n{_watchlist_lines(watchlist)}\n\n"
        + (f"Recent conversation (resolve 'it', 'that one'):\n{recent}\n\n" if recent else "")
        + f"Question: {question}"
    )


async def route_node(state: AdvisorState) -> dict:
    if state.get("mode") == "brief":
        return {"route": {"intent": "brief"}, "entries": []}
    with start_span("pia.advisor.route") as span:
        route, entries = await _route_question(state)
        span.set_attribute("pia.advisor.intent", route.intent)
    logger.info("Advisor route: %s", route.model_dump())
    return {"route": route.model_dump(), "entries": [e.model_dump() for e in entries]}


async def _route_question(state: AdvisorState) -> tuple[Route, list[WatchlistEntry]]:
    """Structured routing call, then ticker resolution; falls back to the agent."""
    question = state.get("question", "")
    watchlist = load_watchlist()
    history = prior_turns(state.get("messages") or [], 4)
    try:
        llm = structured(get_advisor_llm(temperature=0.0), Route)
        route = await llm.ainvoke(_router_prompt(question, watchlist, history))
        if not isinstance(route, Route):
            route = Route.model_validate(route)
    except Exception as exc:
        logger.warning("Advisor router failed (%s); using the agent", exc)
        return Route(intent="agent"), []

    tickers = route.tickers[: settings.ADVISOR_ADHOC_MAX_TICKERS]
    entries = await resolve_entries(tickers, watchlist) if tickers else []
    if route.intent == "why_move":
        entries = entries[:1]
    if route.intent in {"verdict", "why_move"} and not entries:
        route.intent = "agent"
    route.tickers = [e.ticker for e in entries] or tickers
    return route, entries


def after_route(state: AdvisorState) -> str:
    return str((state.get("route") or {}).get("intent") or "agent")


# ---------------------------------------------------------------- verdict
async def assess_node(state: AdvisorState) -> dict:
    results = await asyncio.gather(*(verdict_for(entry) for entry in _entries(state)))
    verdicts: list[dict[str, Any]] = [
        {
            "ticker": v.entry.ticker,
            "call": v.call.model_dump() if v.call else None,
            "evidence": v.evidence.model_dump() if v.evidence else None,
            "headlines": [
                {k: h.get(k) for k in ("title", "source", "link", "published")} for h in v.headlines
            ],
            "errors": v.errors,
        }
        for v in results
    ]
    links = [h for v in verdicts for h in v["headlines"]]
    return {"verdicts": verdicts, "links": links}


def _card_prompt(call: ActionCall, evidence: dict | None, headlines: list[dict], question: str) -> str:
    facts = {
        "action": call.action,
        "confidence": call.confidence,
        "engine_reasons": call.reasons,
        "engine_risk": call.risk,
        "technical": (evidence or {}).get("technical"),
        "analysts": call.analysts.model_dump() if call.analysts else None,
        "news_sentiment": ((evidence or {}).get("news") or {}).get("sentiment"),
    }
    titles = "\n".join(f"- {h.get('title')}" for h in headlines[:5]) or "(none)"
    return (
        f"The user asked: {question}\n"
        f"PIA's decision engine already decided {call.ticker} = {call.action}. Do not change or "
        "question the action. Write up to 3 short reasons that explain it, using only the facts and "
        "headlines below (no new numbers), plus the main risk.\n\n"
        f"Facts:\n{json.dumps(facts, ensure_ascii=False, default=str)}\n\nHeadlines:\n{titles}"
    )


def _clip(text: str, limit: int = MAX_WHY_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


async def write_card_node(state: AdvisorState) -> dict:
    question = state.get("question", "")
    cards: list[str] = []
    for verdict in state.get("verdicts") or []:
        if verdict.get("call") is None:
            reason = "; ".join(verdict.get("errors") or []) or "no market data"
            cards.append(f"{verdict['ticker']}: could not assess ({reason}).")
            continue
        call = ActionCall.model_validate(verdict["call"])
        why: list[str] | None = None
        risk: str | None = None
        try:
            llm = structured(get_advisor_llm(temperature=0.2), CardWording)
            wording = await llm.ainvoke(
                _card_prompt(call, verdict.get("evidence"), verdict.get("headlines") or [], question)
            )
            if isinstance(wording, CardWording):
                why = [_clip(item) for item in wording.why if item.strip()][:3] or None
                risk = _clip(wording.risk) if wording.risk and wording.risk.strip() else None
        except Exception as exc:
            logger.warning("Card wording failed for %s (%s); using engine reasons", call.ticker, exc)
        # Levels and the action always come from the ActionCall, whatever the wording says.
        cards.append(render.card(call, why=why, risk=risk if risk is not None else call.risk))
    return {"answer": "\n\n".join(cards)}


# ---------------------------------------------------------------- brief
async def brief_node(state: AdvisorState) -> dict:
    document = load_state()
    errors: list[str] = []
    if is_state_stale(document):
        from pia.graphs.monitor import run_monitor  # heavy import, only when refreshing

        try:
            await run_monitor(run_type="manual", notify=False)
            document = load_state()
        except Exception as exc:
            logger.warning("Brief refresh failed: %s", exc)
            errors.append(f"refresh failed ({exc})")
    if document is None:
        return {
            "answer": "No Monitor run yet. Run the Monitor first (dashboard Refresh or `pia monitor`).",
            "errors": errors,
        }

    calls = load_calls(document)
    try:
        when = _local(datetime.fromisoformat(str(document.get("last_run")).replace("Z", "+00:00")))
    except ValueError:
        when = _local(datetime.now(UTC))
    assessed = {c.ticker for c in calls}
    missing = [e.ticker for e in load_watchlist() if e.ticker not in assessed]
    text = render.digest(calls, when=when, unavailable=missing)
    if warning := stale_state_warning(document):
        text = f"⚠ {warning}\n\n{text}"
    return {"answer": text, "errors": errors}


# ---------------------------------------------------------------- why_move
def pick_move_day(frame, requested: str | None) -> str | None:
    """Trading day to explain: the requested day (or the session before it), else the latest
    notable move in the last sessions, else the last session."""
    days = [idx.strftime("%Y-%m-%d") for idx in frame.index]
    if not days:
        return None
    if requested:
        try:
            target = date.fromisoformat(requested).isoformat()
        except ValueError:
            target = None
        if target:
            eligible = [d for d in days if d <= target]
            return eligible[-1] if eligible else None
    recent = candidate_moves(frame)
    recent = recent[recent.index.isin(frame.index[-MOVE_LOOKBACK_SESSIONS:])]
    if not recent.empty:
        return str(recent.index[-1].strftime("%Y-%m-%d"))
    return days[-1]


def format_move(entry: WatchlistEntry, day: str, pct: float, payload: dict) -> str:
    when = datetime.strptime(day, "%Y-%m-%d")
    lines = [f"{entry.ticker} {pct:+.1f}% on {when:%a %d %b %Y} (close vs prior close)"]
    market = payload.get("market")
    if market:
        lines.append(
            f"Market {market['pct']:+.1f}% · beta {market['beta']:.2f} · "
            f"excess {market['excess_pct']:+.1f}% ({market['label']})"
        )
    driver = payload.get("driver")
    if driver:
        lines.append(f"Likely driver: {driver}")
    elif payload.get("driver_status") == "unavailable":
        lines.append("Likely driver: unavailable (the model call failed).")
    else:
        lines.append("Likely driver: no headline clearly explains the move.")
    if payload.get("earnings"):
        lines.append("Earnings-related headlines around that day.")
    return "\n".join(lines)


async def why_move_node(state: AdvisorState) -> dict:
    entry = _entries(state)[0]
    route = _route(state)
    frame = await cached_history(entry.ticker)
    if frame is None or frame.empty:
        return {"answer": f"No price history for {entry.ticker}."}
    day = pick_move_day(frame, route.move_date if route else None)
    if day is None:
        return {
            "answer": f"No trading data for {entry.ticker} on or before {route.move_date if route else '?'}."
        }
    returns = daily_returns_pct(frame)
    returns.index = [idx.strftime("%Y-%m-%d") for idx in returns.index]
    pct = float(returns.get(day, 0.0) or 0.0)
    payload = await explain_move(entry, day, pct, frame)
    return {"answer": format_move(entry, day, pct, payload), "links": payload.get("headlines") or []}


# ---------------------------------------------------------------- agent
AGENT_RULES = """You are a personal investment advisor. You help the user make informed decisions about
watchlist instruments and stated capital. You never execute trades and you do not import broker holdings.

Rules:
- Ground every number in the Monitor calls below or in tool results. Never invent prices, returns,
  RSI, risk figures, targets, headlines or currency amounts.
- get_action_call gives PIA's BUY/HOLD/TRIM/SELL call for any ticker; never contradict it.
- Period performance (best/worst last week/month, YTD): call rank_performance (watchlist or
  asset_class) or get_performance (one ticker); periods 1wk|1mo|3mo|ytd|1y.
- Volatility, drawdown, beta: call get_risk.
- Capital allocation: use the investor preferences and watchlist-first names (plus any the user
  names), call get_risk for the names you recommend, then compute_allocation with weights summing
  to 100. Quote only the tool's amounts; if it returns an error, fix the weights and retry.
- Indicator rankings across many tickers ("lowest RSI in tech"): call scan_indicators and state
  its exact_leader.
- News questions: call get_news and cite the headlines.
- Never call a stock an ETF or vice versa; respect the [stock]/[etf]/[etc] tags.
- Frame the output as considerations and trade-offs. State assumptions only where the preferences leave a gap.
- Be compact: lead with 1-3 sentences, then at most 5 short bullets.
- Plain text only: no markdown headings, no **bold**, no [markdown](links).
- No disclaimers ("not financial advice", "do your own research"): the user knows."""


def _calls_block(calls: list[ActionCall], scope: AssetClass | None) -> str:
    rows = [c for c in calls if scope is None or c.asset_class == scope]
    if not rows:
        return "(no Monitor calls yet)"
    return "\n".join(
        f"- {c.ticker} [{c.asset_class}] {c.action} (conf {c.confidence}) {render.price_line(c)}"
        + (f" · {' · '.join(c.reasons)}" if c.reasons else "")
        for c in rows
    )


def agent_system_prompt(
    route: Route | None,
    watchlist: list[WatchlistEntry],
    calls: list[ActionCall],
    question: str = "",
) -> str:
    scope = route.asset_class if route else None
    scoped = [e for e in watchlist if scope is None or e.asset_class == scope]
    skills = select_skills(
        mode="ask",
        question=question,
        watchlist=scoped,
        target_entries=[e for e in scoped if route and e.ticker in route.tickers] or None,
        allocation=bool(route and route.allocation),
    )
    parts = [AGENT_RULES, f"\nToday is {datetime.now(UTC):%Y-%m-%d}."]
    if scope:
        label = ASSET_CLASS_LABELS.get(scope, scope)
        parts.append(
            f"\nThe question is about {label} only. Eligible tickers: "
            + (", ".join(e.ticker for e in scoped) or "(none on the watchlist)")
            + f". Pass asset_class={scope} to rank_performance. Do not discuss other classes."
        )
    parts += [
        "\n=== Investor preferences ===",
        format_preferences_block(load_preferences()),
        "\n=== Watchlist ===",
        _watchlist_lines(scoped),
        "\n=== Latest Monitor calls ===",
        _calls_block(calls, scope),
        "\n=== Skills ===",
        format_skills_block(skills),
    ]
    return "\n".join(parts)


async def agent_node(state: AdvisorState) -> dict:
    route = _route(state)
    question = state.get("question", "")
    scratch = list(state.get("scratch") or [])
    rounds = sum(1 for m in scratch if isinstance(m, AIMessage))
    prompt = [
        SystemMessage(agent_system_prompt(route, load_watchlist(), load_calls(load_state()), question)),
        *prior_turns(state.get("messages") or [], settings.ADVISOR_HISTORY_MAX_TURNS),
        HumanMessage(question),
        *scratch,
    ]
    try:
        llm = get_advisor_llm()
        with start_span("pia.advisor.agent", attributes={"pia.advisor.round": rounds + 1}):
            if rounds >= MAX_TOOL_ROUNDS:
                prompt.append(HumanMessage("Tool budget exhausted: answer now with what you have."))
                response = await llm.ainvoke(prompt)
            else:
                try:
                    response = await llm.bind_tools(TOOLS).ainvoke(prompt)
                except NotImplementedError:
                    logger.warning("Advisor model has no tool calling; plain answer")
                    response = await llm.ainvoke(prompt)
    except Exception as exc:  # provider down, quota, bad key: answer instead of crashing the turn
        logger.exception("Advisor model call failed")
        response = AIMessage(
            f"The Advisor model is unavailable ({_short_error(exc)}). Check the LLM provider settings."
        )
    if not isinstance(response, AIMessage):
        response = AIMessage(text_of(getattr(response, "content", response)))
    return {"scratch": [response]}


def _short_error(exc: Exception) -> str:
    """One readable line from provider errors (Anthropic/OpenAI put it under error.message)."""
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        message = (body.get("error") or {}).get("message") or body.get("message")
        if message:
            return str(message)
    return _clip(str(exc) or type(exc).__name__, 200)


def after_agent(state: AdvisorState) -> str:
    scratch = state.get("scratch") or []
    last = scratch[-1] if scratch else None
    return "tools" if isinstance(last, AIMessage) and last.tool_calls else "guard"


# ---------------------------------------------------------------- guard
def scope_filter(text: str, scope: AssetClass | None, watchlist: list[WatchlistEntry]) -> str:
    """Drop lines naming a watchlist ticker of another asset class (hard scope rule)."""
    if scope is None:
        return text
    banned = [e.ticker.upper() for e in watchlist if e.asset_class != scope]
    if not banned:
        return text
    pattern = re.compile(r"\b(" + "|".join(re.escape(t) for t in banned) + r")\b", re.IGNORECASE)
    kept = [line for line in text.splitlines() if not pattern.search(line)]
    return "\n".join(kept)


def links_footer(headlines: list[dict], tickers: list[str]) -> str | None:
    lines: list[str] = []
    seen: set[str] = set()
    for item in headlines:
        url = str(item.get("link") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        lines.append(f"• {_clip(str(item.get('title') or url), 70)} — {url}")
        if len(lines) >= LINK_HEADLINES:
            break
    lines += [f"• {t} quote — https://finance.yahoo.com/quote/{t}" for t in tickers[:LINK_QUOTES]]
    return "LINKS\n" + "\n".join(lines) if lines else None


_DISCLAIMER_LINE = re.compile(
    r"^\W*(this is )?not (financial|investment) advice\W*$", re.IGNORECASE | re.MULTILINE
)


def finalize(text: str, *, max_chars: int = MAX_ANSWER_CHARS) -> str:
    """Drop stand-alone disclaimer lines, collapse blank-line runs and cap the length."""
    body = _DISCLAIMER_LINE.sub("", text).strip()
    body = re.sub(r"\n{3,}", "\n\n", body)
    if len(body) > max_chars:
        body = body[: max_chars - 1].rstrip() + "…"
    return body


def _agent_headlines(scratch: Sequence[BaseMessage]) -> list[dict]:
    out: list[dict] = []
    for message in scratch:
        if getattr(message, "name", None) != "get_news":
            continue
        try:
            out += json.loads(text_of(message.content)).get("headlines") or []
        except (json.JSONDecodeError, AttributeError):
            continue
    return out


def guard_node(state: AdvisorState) -> dict:
    route = _route(state)
    intent = after_route(state)
    links = list(state.get("links") or [])
    if intent == "agent":
        scratch = state.get("scratch") or []
        text = text_of(scratch[-1].content).strip() if scratch else ""
        text = scope_filter(text, route.asset_class if route else None, load_watchlist()) or (
            "I could not produce an answer for that question."
        )
        if warning := stale_state_warning(load_state()):
            text = f"⚠ {warning}\n\n{text}"
        links += _agent_headlines(scratch)
    else:
        text = state.get("answer") or "No answer."

    tickers = route.tickers if route and intent != "brief" else []
    if intent != "brief" and (footer := links_footer(links, tickers)):
        text = f"{text.rstrip()}\n\n{footer}"
    answer = finalize(text)

    # Keep the checkpointed conversation bounded.
    messages = state.get("messages") or []
    keep = 2 * settings.ADVISOR_HISTORY_MAX_TURNS
    stale = [RemoveMessage(id=m.id) for m in messages[: max(0, len(messages) + 1 - keep)] if m.id]
    return {"answer": answer, "messages": [*stale, AIMessage(answer)], "scratch": None}


# ---------------------------------------------------------------- graph
def build_advisor_graph(checkpointer: BaseCheckpointSaver | None = None):
    builder = StateGraph(AdvisorState)
    builder.add_node("route", route_node)
    builder.add_node("assess", assess_node)
    builder.add_node("write_card", write_card_node)
    builder.add_node("brief", brief_node)
    builder.add_node("why_move", why_move_node)
    builder.add_node("agent", agent_node)
    builder.add_node("tools", ToolNode(TOOLS, messages_key="scratch"))
    builder.add_node("guard", guard_node)
    builder.add_edge(START, "route")
    builder.add_conditional_edges(
        "route",
        after_route,
        {"verdict": "assess", "brief": "brief", "why_move": "why_move", "agent": "agent"},
    )
    builder.add_edge("assess", "write_card")
    builder.add_edge("write_card", "guard")
    builder.add_edge("brief", "guard")
    builder.add_edge("why_move", "guard")
    builder.add_conditional_edges("agent", after_agent, {"tools": "tools", "guard": "guard"})
    builder.add_edge("tools", "agent")
    builder.add_edge("guard", END)
    return builder.compile(checkpointer=checkpointer)


@asynccontextmanager
async def open_advisor(path: Path | None = None) -> AsyncIterator[Any]:
    """Compiled Advisor graph checkpointed in data/pia.db (shared with store.py, WAL mode)."""
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    db = path or store.DB_PATH
    db.parent.mkdir(parents=True, exist_ok=True)
    async with AsyncSqliteSaver.from_conn_string(str(db)) as saver:
        await saver.conn.execute("PRAGMA journal_mode=WAL")
        await saver.conn.execute("PRAGMA busy_timeout=10000")
        yield build_advisor_graph(saver)


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 2 * MAX_TOOL_ROUNDS + 10}


def _route_status(route: dict, entries: list[dict]) -> str:
    tickers = ", ".join(e["ticker"] for e in entries)
    return {
        "verdict": f"📊 Assessing {tickers}…",
        "why_move": f"📈 Explaining the {tickers} move…",
        "brief": "🧠 Building the brief…",
    }.get(str(route.get("intent")), "🧠 Thinking…")


def _tool_status(message: AIMessage) -> str:
    parts = []
    for call in message.tool_calls:
        template = TOOL_STATUS.get(call["name"], call["name"])
        parts.append(template.format(ticker=str(call.get("args", {}).get("ticker", "")).upper()))
    return "🔧 " + "; ".join(dict.fromkeys(parts)) + "…"


async def astream_answer(
    graph: Any, *, thread_id: str, mode: str, question: str
) -> AsyncIterator[tuple[str, str]]:
    """Run one turn; yields ("status", text), ("token", text), then ("done", answer).

    Tokens come only from the agent's final wording (verdict cards, briefs and move
    explanations arrive whole in "done"). A "status" after tokens means the model went
    on to call tools, so clients should discard the partial text.
    """
    label = question if mode == "ask" and question else BRIEF_LABEL
    payload: dict[str, Any] = {
        "messages": [HumanMessage(label)],
        "mode": mode,
        "question": question,
        "route": {},
        "entries": [],
        "verdicts": [],
        "answer": "",
        "scratch": None,
        "links": None,
        "errors": None,
    }
    config = _config(thread_id)
    yield ("status", "🧠 Building the brief…" if mode == "brief" else "🧠 Reading the question…")
    async for stream_mode, chunk in graph.astream(payload, config, stream_mode=["updates", "messages"]):
        if stream_mode == "messages":
            message, meta = chunk
            if meta.get("langgraph_node") == "agent" and (text := text_of(message.content)):
                yield ("token", text)
            continue
        for node, update in (chunk or {}).items():
            if node == "route" and update and mode == "ask":
                yield ("status", _route_status(update.get("route") or {}, update.get("entries") or []))
            elif node == "agent" and update:
                last = (update.get("scratch") or [None])[-1]
                if isinstance(last, AIMessage) and last.tool_calls:
                    yield ("status", _tool_status(last))
    final = await graph.aget_state(config)
    yield ("done", str(final.values.get("answer") or ""))
    if graph.checkpointer is not None and hasattr(graph.checkpointer, "aprune"):
        try:
            await graph.checkpointer.aprune([thread_id], strategy="keep_latest")
        except Exception:  # pruning is housekeeping only
            logger.debug("Checkpoint prune failed", exc_info=True)


async def ask(graph: Any, *, thread_id: str, mode: str, question: str) -> str:
    """Non-streaming convenience wrapper around :func:`astream_answer`."""
    answer = ""
    async for kind, text in astream_answer(graph, thread_id=thread_id, mode=mode, question=question):
        if kind == "done":
            answer = text
    return answer


async def history(graph: Any, thread_id: str) -> list[dict]:
    """Checkpointed turns as [{"role": "user"|"assistant", "content": str}]."""
    snapshot = await graph.aget_state(_config(thread_id))
    turns = []
    for message in (snapshot.values or {}).get("messages") or []:
        if isinstance(message, HumanMessage):
            turns.append({"role": "user", "content": text_of(message.content)})
        elif isinstance(message, AIMessage):
            turns.append({"role": "assistant", "content": text_of(message.content)})
    return turns


async def clear(graph: Any, thread_id: str) -> None:
    await graph.checkpointer.adelete_thread(thread_id)
    logger.info("Advisor thread %s cleared", thread_id)
