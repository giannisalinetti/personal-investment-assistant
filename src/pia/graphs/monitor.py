"""Monitor graph.

    START → load ─(closed)→ persist → END
              └─ Send per ticker → assess ┐
              └─ Send            → news   ┴→ decide → diff → notify → persist → END

Notification rules (see plan_digest):
- manual runs (dashboard Refresh, pia-run/pia-graph) always send the full digest unless quiet;
- end_of_day always sends the full digest;
- pre_market / midday send only tickers whose action changed since the last run.
"""

from __future__ import annotations

import logging
import operator
from collections.abc import Mapping
from datetime import datetime
from typing import Annotated, TypedDict
from zoneinfo import ZoneInfo

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from pia import render, store
from pia.config import WatchlistEntry, load_watchlist, settings
from pia.decide import decide
from pia.graphs.assess import assess
from pia.graphs.news import collect_headlines, score_news
from pia.models import Action, ActionCall, Evidence, NewsView
from pia.telemetry import start_span
from pia.tools.email_client import email_configured, send_market_update_email
from pia.tools.market_calendar import log_skipped_run, should_skip_run
from pia.tools.telegram_client import send_telegram_message, telegram_configured

logger = logging.getLogger(__name__)

RUN_TYPES = ("pre_market", "midday", "end_of_day", "manual")
GATED_RUNS = frozenset({"pre_market", "midday"})


class MonitorState(TypedDict, total=False):
    run_type: str
    notify: bool
    started_at: str
    entries: list[WatchlistEntry]
    skipped: bool
    evidence: Annotated[list[Evidence], operator.add]
    headlines: dict[str, list[dict]]
    news: dict[str, NewsView]
    calls: list[ActionCall]
    previous: dict[str, Action]
    changed: dict[str, Action]
    digest: str
    message: str | None
    notified: bool
    errors: Annotated[list[str], operator.add]


# ---------------------------------------------------------------- pure rules


def changed_actions(calls: list[ActionCall], previous: Mapping[str, Action]) -> dict[str, Action]:
    """ticker -> previous action, for tickers whose action changed (no baseline = no change)."""
    return {
        c.ticker: previous[c.ticker] for c in calls if c.ticker in previous and previous[c.ticker] != c.action
    }


def plan_digest(
    run_type: str, calls: list[ActionCall], changed: Mapping[str, Action], *, notify: bool = True
) -> list[ActionCall] | None:
    """Calls to put in the notification, or None when nothing should be sent."""
    if not notify:
        return None
    if run_type in GATED_RUNS:
        return [c for c in calls if c.ticker in changed] or None
    return calls


# ---------------------------------------------------------------- nodes


def load_node(state: MonitorState) -> dict:
    entries = load_watchlist()
    run_type = state.get("run_type", "manual")
    skipped = False
    if run_type != "manual":  # manual runs bypass the market calendar
        skipped, reason, _ = should_skip_run(entries)
        if skipped:
            log_skipped_run(reason, run_type=run_type)
    logger.info("Monitor load: run_type=%s tickers=%d skipped=%s", run_type, len(entries), skipped)
    return {"entries": entries, "skipped": skipped}


def fan_out(state: MonitorState) -> list[Send] | str:
    if state.get("skipped"):
        return "persist"
    entries = state["entries"]
    return [Send("assess", {"entry": e}) for e in entries] + [Send("news", {"entries": entries})]


async def assess_node(payload: dict) -> dict:
    evidence, error = await assess(payload["entry"])
    return {"evidence": [evidence] if evidence else [], "errors": [error] if error else []}


async def news_node(payload: dict) -> dict:
    entries = payload["entries"]
    try:
        headlines, feed_errors = await collect_headlines(entries)
    except Exception as exc:
        return {"headlines": {}, "news": {}, "errors": [f"News fetch failed ({exc})"]}
    news, score_errors = await score_news(headlines, entries)
    return {"headlines": headlines, "news": news, "errors": feed_errors + score_errors}


def decide_node(state: MonitorState) -> dict:
    by_ticker = {e.ticker: e for e in state.get("evidence", [])}
    news = state.get("news") or {}
    calls = [
        decide(by_ticker[e.ticker].model_copy(update={"news": news.get(e.ticker, NewsView())}))
        for e in state["entries"]
        if e.ticker in by_ticker
    ]
    return {"calls": calls}


def diff_node(state: MonitorState) -> dict:
    calls = state["calls"]
    previous = store.last_actions()
    changed = changed_actions(calls, previous)
    when = datetime.now(ZoneInfo(settings.TIMEZONE))
    run_type = state.get("run_type", "manual")
    selected = plan_digest(run_type, calls, changed, notify=state.get("notify", True))
    assessed = {c.ticker for c in calls}
    unavailable = [e.ticker for e in state["entries"] if e.ticker not in assessed]
    # Change-only messages stay about changes; full digests flag unassessable tickers.
    flagged = () if run_type in GATED_RUNS else unavailable
    return {
        "previous": previous,
        "changed": changed,
        "digest": render.digest(calls, when=when, previous=changed, unavailable=unavailable),
        "message": render.digest(selected, when=when, previous=changed, unavailable=flagged)
        if selected
        else None,
    }


async def notify_node(state: MonitorState) -> dict:
    message = state.get("message")
    if not message:
        logger.info("Monitor: nothing to notify")
        return {"notified": False}
    errors: list[str] = []
    sent = False
    if telegram_configured():
        try:
            await send_telegram_message(render.telegram(message))
            sent = True
        except Exception as exc:
            logger.exception("Telegram dispatch failed")
            errors.append(f"Telegram dispatch failed ({exc})")
    if email_configured():
        try:
            await send_market_update_email(message, run_type=state.get("run_type", "manual"))
            sent = True
        except Exception as exc:
            logger.exception("Email dispatch failed")
            errors.append(f"Email dispatch failed ({exc})")
    if not sent and not errors:
        logger.info("Monitor: no notification channel configured")
    return {"notified": sent, "errors": errors}


def persist_node(state: MonitorState) -> dict:
    from pia.state_persistence import persist_monitor  # avoid import cycle at module load

    persist_monitor(state)
    store.record_run(
        run_type=state.get("run_type", "manual"),
        calls=state.get("calls") or [],
        skipped=bool(state.get("skipped")),
        notified=bool(state.get("notified")),
        changed=state.get("changed") or {},
        digest=state.get("message"),
    )
    return {}


# ---------------------------------------------------------------- graph


def _traced(name: str, fn):
    async def wrapped(state):
        with start_span(f"pia.monitor.{name}", attributes={"pia.graph.node": name}):
            result = fn(state)
            return await result if hasattr(result, "__await__") else result

    return wrapped


def build_monitor_graph():
    builder = StateGraph(MonitorState)
    for name, fn in (
        ("load", load_node),
        ("assess", assess_node),
        ("news", news_node),
        ("decide", decide_node),
        ("diff", diff_node),
        ("notify", notify_node),
        ("persist", persist_node),
    ):
        builder.add_node(name, _traced(name, fn))
    builder.add_edge(START, "load")
    builder.add_conditional_edges("load", fan_out, ["assess", "news", "persist"])
    builder.add_edge("assess", "decide")
    builder.add_edge("news", "decide")
    builder.add_edge("decide", "diff")
    builder.add_edge("diff", "notify")
    builder.add_edge("notify", "persist")
    builder.add_edge("persist", END)
    # Never inherit a caller's checkpointer (e.g. when run inside the Advisor graph).
    return builder.compile(checkpointer=False)


monitor_graph = build_monitor_graph()


async def run_monitor(*, run_type: str = "manual", notify: bool = True) -> MonitorState:
    if run_type not in RUN_TYPES:
        raise ValueError(f"Invalid run_type: {run_type}")
    started = datetime.now(ZoneInfo(settings.TIMEZONE)).isoformat()
    logger.info("Monitor run starting: run_type=%s notify=%s", run_type, notify)
    result: MonitorState = await monitor_graph.ainvoke(
        {"run_type": run_type, "notify": notify, "started_at": started, "evidence": [], "errors": []}
    )
    logger.info(
        "Monitor run done: calls=%d changed=%d notified=%s errors=%d",
        len(result.get("calls") or []),
        len(result.get("changed") or {}),
        result.get("notified"),
        len(result.get("errors") or []),
    )
    return result
