"""assess_ticker subgraph: one watchlist entry -> Evidence (prices ∥ analysts -> build).

Shared by the Monitor graph (fan-out per ticker) and, from Phase 4, the Advisor.
News is scored separately in one batched LLM call and joined in decide().
"""

from __future__ import annotations

import asyncio
import logging
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from pia.config import WatchlistEntry
from pia.models import AnalystView, Evidence, TechnicalView
from pia.tools.analysts import fetch_analyst_view
from pia.tools.quote_tool import fetch_quote
from pia.tools.technicals import technical_view
from pia.tools.yfinance_tool import fetch_ohlcv

logger = logging.getLogger(__name__)

# ~1y of candles so EMA200 is available.
HISTORY_PERIOD = "1y"


class AssessState(TypedDict, total=False):
    entry: WatchlistEntry
    technical: TechnicalView | None
    currency: str
    analysts: AnalystView | None
    evidence: Evidence | None
    error: str | None


async def prices_node(state: AssessState) -> dict:
    entry = state["entry"]
    try:
        frame, quote = await asyncio.gather(
            fetch_ohlcv(entry.ticker, period=HISTORY_PERIOD),
            fetch_quote(entry.ticker),
        )
    except Exception as exc:
        return {"technical": None, "error": f"{entry.ticker}: price fetch failed ({exc})"}
    if frame is None or frame.empty:
        return {"technical": None, "error": f"{entry.ticker}: no price history"}
    return {"technical": technical_view(frame), "currency": (quote or {}).get("currency") or "USD"}


async def analysts_node(state: AssessState) -> dict:
    entry = state["entry"]
    return {"analysts": await fetch_analyst_view(entry.ticker, entry.asset_class)}


def build_node(state: AssessState) -> dict:
    technical = state.get("technical")
    if technical is None:
        return {"evidence": None}
    entry = state["entry"]
    return {
        "evidence": Evidence(
            ticker=entry.ticker,
            name=entry.name,
            asset_class=entry.asset_class,
            currency=state.get("currency") or "USD",
            technical=technical,
            analysts=state.get("analysts"),
        )
    }


def build_assess_graph():
    builder = StateGraph(AssessState)
    builder.add_node("prices", prices_node)
    builder.add_node("analysts", analysts_node)
    builder.add_node("build", build_node)
    builder.add_edge(START, "prices")
    builder.add_edge(START, "analysts")
    builder.add_edge(["prices", "analysts"], "build")
    builder.add_edge("build", END)
    # Never inherit a caller's checkpointer (e.g. when run inside the Advisor graph).
    return builder.compile(checkpointer=False)


assess_graph = build_assess_graph()


async def assess(entry: WatchlistEntry) -> tuple[Evidence | None, str | None]:
    """Run the subgraph for one entry; returns (evidence, error)."""
    result = await assess_graph.ainvoke({"entry": entry})
    return result.get("evidence"), result.get("error")
