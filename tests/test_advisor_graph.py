"""Advisor graph: routing, verdict parity with decide(), brief, why_move, agent, guard, memory."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import mock

import pandas as pd
import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from pia import render
from pia.config import WatchlistEntry
from pia.decide import decide
from pia.graphs import advisor
from pia.graphs.advisor import CardWording, Route
from pia.investor_preferences import default_preferences
from pia.models import AnalystView, Evidence, TechnicalView

WATCHLIST = [
    WatchlistEntry(ticker="ASML.AS", name="ASML Holding", asset_class="stock"),
    WatchlistEntry(ticker="MU", name="Micron", asset_class="stock"),
    WatchlistEntry(ticker="QQQ", name="Nasdaq 100 ETF", asset_class="etf"),
    WatchlistEntry(ticker="SPY", name="S&P 500 ETF", asset_class="etf"),
]

BUY_EVIDENCE = Evidence(
    ticker="ASML.AS",
    name="ASML Holding",
    currency="EUR",
    technical=TechnicalView(
        price=682, rsi=31, macd_above_signal=True, ema50=670, ema200=620, atr=26, pct_from_high=-9
    ),
    analysts=AnalystView(strong_buy=10, buy=18, hold=5, sell=1, target_mean=810.0, upgrades_30d=2),
)


def _document(*, calls=None, last_run: datetime | None = None) -> dict:
    return {
        "version": 2,
        "last_run": (last_run or datetime.now(UTC)).isoformat(),
        "calls": [c.model_dump() for c in (calls or [decide(BUY_EVIDENCE)])],
    }


@pytest.fixture
def h(fake_llm):
    """Advisor graph on an in-memory checkpointer with every external call stubbed."""
    fake = fake_llm
    state = SimpleNamespace(document=_document(), stale=False)
    with (
        mock.patch.object(advisor, "get_advisor_llm", lambda **_: fake),
        mock.patch.object(advisor, "load_watchlist", lambda: WATCHLIST),
        mock.patch("pia.graphs.advisor_tools.load_watchlist", lambda: WATCHLIST),
        mock.patch.object(advisor, "load_state", lambda: state.document),
        mock.patch.object(advisor, "is_state_stale", lambda _doc: state.stale),
        mock.patch.object(advisor, "load_preferences", default_preferences),
        mock.patch("pia.graphs.advisor_tools.assess", mock.AsyncMock(return_value=(BUY_EVIDENCE, None))),
        mock.patch("pia.graphs.advisor_tools.collect_headlines", mock.AsyncMock(return_value=({}, []))),
        mock.patch("pia.graphs.advisor_tools._lookup_sync", lambda _t: None),
    ):
        yield SimpleNamespace(
            fake=fake,
            state=state,
            graph=advisor.build_advisor_graph(InMemorySaver()),
        )


async def _ask(h, question: str, *, mode: str = "ask", thread: str = "t") -> str:
    return await advisor.ask(h.graph, thread_id=thread, mode=mode, question=question)


# ---------------------------------------------------------------- verdict
async def test_verdict_card_action_and_levels_come_from_decide(h):
    h.fake.structured = [
        Route(intent="verdict", tickers=["ASML"]),
        CardWording(why=["Analysts now say SELL", "Oversold bounce"], risk="Export rules"),
    ]
    answer = await _ask(h, "Should I buy ASML?")

    call = decide(BUY_EVIDENCE)
    expected = render.card(call, why=["Analysts now say SELL", "Oversold bounce"], risk="Export rules")
    assert expected in answer
    assert answer.startswith("**ASML.AS** — BUY  (confidence: High)")  # wording cannot flip the action
    assert "https://finance.yahoo.com/quote/ASML.AS" in answer
    assert h.fake.prompts == []  # no free-form LLM call on the verdict path


async def test_card_wording_failure_falls_back_to_engine_reasons(h):
    h.fake.structured = [Route(intent="verdict", tickers=["ASML.AS"]), RuntimeError("model down")]
    answer = await _ask(h, "Should I buy ASML?")
    for reason in decide(BUY_EVIDENCE).reasons:
        assert f"• {reason}" in answer


async def test_verdict_without_known_ticker_goes_to_agent(h):
    h.fake.structured = [Route(intent="verdict", tickers=["NOPE"])]
    h.fake.replies = [AIMessage("I could not find that ticker.")]
    answer = await _ask(h, "Should I buy NOPE?")
    assert answer.startswith("I could not find that ticker.")


# ---------------------------------------------------------------- agent
async def test_router_failure_falls_back_to_agent(h):
    h.fake.structured = [RuntimeError("bad json")]
    h.fake.replies = [AIMessage("General answer.")]
    answer = await _ask(h, "What do you think about the market?")
    assert answer.startswith("General answer.")
    assert "get_action_call" in h.fake.bound_tools and "scan_indicators" in h.fake.bound_tools


async def test_agent_runs_tool_then_answers(h):
    h.fake.structured = [Route(intent="agent")]
    h.fake.replies = [
        AIMessage("", tool_calls=[{"name": "get_quote", "args": {"ticker": "AAPL"}, "id": "c1"}]),
        AIMessage("AAPL is around 190 USD."),
    ]
    quote = {"ticker": "AAPL", "price": 190.0, "currency": "USD"}
    with mock.patch("pia.tools.quote_tool._fetch_quote_sync", return_value=quote):
        answer = await _ask(h, "What is AAPL trading at?")
    assert answer.startswith("AAPL is around 190 USD.")
    tool_messages = [m for m in h.fake.prompts[1] if isinstance(m, ToolMessage)]
    assert len(tool_messages) == 1 and '"price": 190.0' in str(tool_messages[0].content)


async def test_etf_scope_keeps_stocks_out(h):
    h.fake.structured = [Route(intent="agent", asset_class="etf")]
    h.fake.replies = [AIMessage("QQQ led last week.\nMU would be a stock pick.\nSPY lagged.")]
    answer = await _ask(h, "Best performing ETF last week?")

    assert "QQQ led last week." in answer and "SPY lagged." in answer
    assert "MU" not in answer
    system = str(h.fake.prompts[0][0].content)
    assert "Eligible tickers: QQQ, SPY" in system and "asset_class=etf" in system
    assert "- MU" not in system and "ASML" not in system


async def test_allocation_route_activates_portfolio_skill(h):
    h.fake.structured = [Route(intent="agent", allocation=True)]
    h.fake.replies = [AIMessage("Split it 60/40.")]
    await _ask(h, "How should I invest €50,000?")
    assert "portfolio-allocation" in str(h.fake.prompts[0][0].content)


async def test_agent_sees_prior_turns(h):
    h.fake.structured = [Route(intent="agent"), Route(intent="agent")]
    h.fake.replies = [AIMessage("First answer."), AIMessage("Second answer.")]
    await _ask(h, "First question?")
    await _ask(h, "And then?")
    contents = [str(m.content) for m in h.fake.prompts[1]]
    assert "First question?" in contents
    assert any(c.startswith("First answer.") for c in contents)
    assert contents[-1] == "And then?"


# ---------------------------------------------------------------- brief
async def test_brief_is_digest_of_persisted_calls(h):
    answer = await _ask(h, "", mode="brief")
    assert answer.startswith("PIA · ")
    assert "ASML.AS" in answer and "🟢 BUY" in answer
    assert "Not financial advice" not in answer
    assert h.fake.structured_prompts == [] and h.fake.prompts == []  # no LLM at all


async def test_stale_brief_refreshes_monitor_first(h):
    h.state.stale = True
    run = mock.AsyncMock()
    with mock.patch("pia.graphs.monitor.run_monitor", run):
        answer = await _ask(h, "", mode="brief")
    run.assert_awaited_once_with(run_type="manual", notify=False)
    assert answer.startswith("PIA · ")


# ---------------------------------------------------------------- why_move
def _frame() -> pd.DataFrame:
    idx = pd.to_datetime(["2026-07-27", "2026-07-28", "2026-07-29", "2026-07-30", "2026-07-31"])
    close = [100.0, 100.0, 100.0, 105.0, 104.0]
    return pd.DataFrame(
        {"open": close, "high": close, "low": close, "close": close, "volume": 1.0}, index=idx
    )


async def test_why_move_explains_requested_day(h):
    h.fake.structured = [Route(intent="why_move", tickers=["MU"], move_date="2026-07-30")]
    payload = {
        "driver": "Earnings beat and raised guidance",
        "driver_status": "ok",
        "market": {"pct": 0.4, "beta": 1.2, "excess_pct": 4.5, "label": "stock-specific"},
        "earnings": True,
        "headlines": [{"title": "Micron beats estimates", "link": "https://news.example/mu"}],
    }
    explain = mock.AsyncMock(return_value=payload)
    with (
        mock.patch.object(advisor, "cached_history", mock.AsyncMock(return_value=_frame())),
        mock.patch.object(advisor, "explain_move", explain),
    ):
        answer = await _ask(h, "Why did Micron jump on 30 July?")

    entry, day, pct, _frame_arg = explain.await_args.args
    assert entry.ticker == "MU" and day == "2026-07-30" and pct == pytest.approx(5.0)
    assert answer.startswith("MU +5.0% on Thu 30 Jul 2026")
    assert "Likely driver: Earnings beat and raised guidance" in answer
    assert "https://news.example/mu" in answer


def test_pick_move_day():
    frame = _frame()
    assert advisor.pick_move_day(frame, "2026-08-01") == "2026-07-31"  # weekend → last session
    assert advisor.pick_move_day(frame, "2026-07-01") is None
    assert advisor.pick_move_day(frame, None) == "2026-07-30"  # latest notable move (+5%)
    flat = frame.assign(close=100.0)
    assert advisor.pick_move_day(flat, None) == "2026-07-31"  # no notable move: last session


# ---------------------------------------------------------------- guard
def test_finalize_collapses_blank_runs_and_caps_length():
    assert advisor.finalize("Card one\n\n\n\nCard two\n") == "Card one\n\nCard two"
    assert advisor.finalize("Answer.\n\nNot financial advice.") == "Answer."
    assert advisor.finalize("*This is not investment advice.*\nMore") == "More"
    assert "not financial advice to me" in advisor.finalize("He said it was not financial advice to me.")
    assert len(advisor.finalize("x" * 10_000, max_chars=100)) < 130


def test_scope_filter_drops_other_class_lines():
    text = "QQQ is up.\nMU looks oversold.\nGeneral note."
    assert advisor.scope_filter(text, "etf", WATCHLIST) == "QQQ is up.\nGeneral note."
    assert advisor.scope_filter(text, None, WATCHLIST) == text


async def test_agent_answer_carries_stale_warning(h):
    h.state.document = _document(last_run=datetime(2026, 1, 1, tzinfo=UTC))
    h.fake.structured = [Route(intent="agent")]
    h.fake.replies = [AIMessage("Answer.")]
    answer = await _ask(h, "Anything new?")
    assert answer.startswith("⚠ ")


# ---------------------------------------------------------------- memory and streaming
async def test_sqlite_checkpointer_round_trip_and_clear(h, tmp_path):
    with mock.patch.object(advisor.settings, "ADVISOR_HISTORY_MAX_TURNS", 1):
        async with advisor.open_advisor(tmp_path / "pia.db") as graph:
            await advisor.ask(graph, thread_id="web", mode="brief", question="")
            await advisor.ask(graph, thread_id="web", mode="brief", question="")
            turns = await advisor.history(graph, "web")
            assert [t["role"] for t in turns] == ["user", "assistant"]  # capped to 1 turn
            assert turns[0]["content"] == "/brief"
            assert await advisor.history(graph, "telegram:1") == []

            await advisor.clear(graph, "web")
            assert await advisor.history(graph, "web") == []

        async with advisor.open_advisor(tmp_path / "pia.db") as graph:  # survives a restart
            await advisor.ask(graph, thread_id="cli", mode="brief", question="")
        async with advisor.open_advisor(tmp_path / "pia.db") as graph:
            assert len(await advisor.history(graph, "cli")) == 2


async def test_stream_emits_status_tokens_then_done(h):
    h.fake.structured = [Route(intent="agent")]
    h.fake.replies = [
        AIMessage("", tool_calls=[{"name": "get_quote", "args": {"ticker": "AAPL"}, "id": "c1"}]),
        AIMessage("AAPL is around 190 USD."),
    ]
    events = []
    with mock.patch(
        "pia.tools.quote_tool._fetch_quote_sync", return_value={"ticker": "AAPL", "price": 190.0}
    ):
        async for event in advisor.astream_answer(h.graph, thread_id="s", mode="ask", question="AAPL?"):
            events.append(event)

    kinds = [kind for kind, _ in events]
    assert kinds[0] == "status" and kinds[-1] == "done"
    assert ("status", "🔧 Fetching a quote for AAPL…") in events
    tokens = "".join(text for kind, text in events if kind == "token")
    assert tokens == "AAPL is around 190 USD."
    assert kinds.index("token") > kinds.index("status", 1)
    assert events[-1][1].startswith("AAPL is around 190 USD.")


def test_web_stream_sidebar_and_clear(h):
    from fastapi.testclient import TestClient

    from pia.web import app as web_app

    app = web_app.create_app()
    app.state.advisor = h.graph  # the lifespan normally opens the SQLite-backed graph
    client = TestClient(app)

    body = client.get("/api/advisor/stream", params={"mode": "brief"}).text
    events = [line.removeprefix("event: ") for line in body.splitlines() if line.startswith("event: ")]
    assert events[0] == "status" and events[-1] == "done"
    assert "assistant_html" in body

    exchanges = client.get("/api/advisor/exchanges").json()["exchanges"]
    assert [e["preview"] for e in exchanges] == ["/brief"]
    assert client.get("/api/advisor/exchanges/0").json()["assistant"].startswith("PIA · ")

    assert client.post("/api/advisor/clear").json() == {"cleared": True}
    assert client.get("/api/advisor/exchanges").json()["exchanges"] == []


async def test_subgraphs_do_not_inherit_the_advisor_checkpointer(h, monkeypatch, tmp_path):
    """Regression: the moves subgraph (DataFrame state) ran on the Advisor's checkpointer."""
    from pia.graphs import moves

    monkeypatch.setattr("pia.store.DB_PATH", tmp_path / "pia.db")
    monkeypatch.setattr(moves, "fetch_feed", mock.AsyncMock(return_value=[]))
    monkeypatch.setattr(moves, "cached_history", mock.AsyncMock(return_value=None))
    monkeypatch.setattr(advisor, "cached_history", mock.AsyncMock(return_value=_frame()))
    h.fake.structured = [Route(intent="why_move", tickers=["MU"])]
    answer = await _ask(h, "Why did Micron move?")
    assert answer.startswith("MU +5.0% on Thu 30 Jul 2026")
    assert "no headline clearly explains" in answer


async def test_model_failure_becomes_an_answer(h):
    h.fake.structured = [RuntimeError("router down")]
    with mock.patch.object(h.fake, "_next", side_effect=RuntimeError("credit balance is too low")):
        answer = await _ask(h, "Anything?")
    assert answer.startswith("The Advisor model is unavailable (credit balance is too low).")
    assert [t["role"] for t in await advisor.history(h.graph, "t")] == ["user", "assistant"]
