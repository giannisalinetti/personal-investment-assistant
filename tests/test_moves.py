"""Notable-move detection, market context, headline ranking and the explanation graph."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from pia.config import WatchlistEntry
from pia.graphs import moves
from pia.tools.news_fetcher import dated_google_news_feed, split_publisher
from pia.web import chart

MSFT = WatchlistEntry(ticker="MSFT", name="Microsoft Corp.", asset_class="stock")


def frame_from_returns(returns_pct: list[float], start: str = "2025-01-01") -> pd.DataFrame:
    close = 100 * np.cumprod([1.0] + [1 + r / 100 for r in returns_pct])
    return pd.DataFrame({"close": close}, index=pd.bdate_range(start, periods=len(close)))


def quiet_returns(n: int, seed: int = 1) -> list[float]:
    return list(np.random.default_rng(seed).normal(0, 0.5, n))


# ---------------------------------------------------------------- detection


def test_detects_large_moves_and_ignores_noise():
    returns = quiet_returns(200)
    returns[150] = 6.0
    returns[180] = -4.5
    frame = frame_from_returns(returns)
    found = chart.detect_moves(frame, "6m")
    assert [m["d"] for m in found] == [
        frame.index[151].strftime("%Y-%m-%d"),
        frame.index[181].strftime("%Y-%m-%d"),
    ]
    assert found[0]["pct"] == pytest.approx(6.0, abs=0.01)
    assert chart.move_on(frame, found[1]["d"]) == pytest.approx(-4.5, abs=0.01)
    assert chart.move_on(frame, frame.index[100].strftime("%Y-%m-%d")) is None


def test_threshold_scales_with_volatility():
    returns = list(np.random.default_rng(2).normal(0, 3.0, 200))  # very volatile instrument
    returns[190] = 3.5  # big for a quiet stock, routine here
    frame = frame_from_returns(returns)
    assert chart.move_on(frame, frame.index[191].strftime("%Y-%m-%d")) is None


def test_moves_are_capped_to_the_largest():
    returns = quiet_returns(300)
    spikes = list(range(50, 300, 25))  # 10 spikes, each outside the previous one's vol window
    for k, i in enumerate(spikes):
        returns[i] = 5.0 + k * 0.1
    frame = frame_from_returns(returns)
    found = chart.detect_moves(frame, "1y")
    assert len(found) == chart.MAX_MOVES
    assert min(m["pct"] for m in found) == pytest.approx(5.2, abs=0.01)  # two smallest dropped


def test_adjacent_moves_keep_the_larger():
    returns = quiet_returns(200)
    returns[180], returns[181] = 6.0, 7.0
    frame = frame_from_returns(returns)
    assert chart.move_on(frame, frame.index[181].strftime("%Y-%m-%d")) is not None  # both qualify
    found = chart.detect_moves(frame, "1m")
    assert [m["pct"] for m in found] == [pytest.approx(7.0, abs=0.01)]


# ---------------------------------------------------------------- market context


def test_market_context_beta_and_label():
    rng = np.random.default_rng(3)
    market = list(rng.normal(0, 1.0, 300))
    stock = [1.5 * m for m in market]  # beta 1.5, no idiosyncratic noise
    stock[280] = 1.5 * market[280] + 8.0  # stock-specific jump
    market[290], stock[290] = 4.0, 6.0  # pure market day
    frame, bench = frame_from_returns(stock), frame_from_returns(market)
    day = frame.index[281].strftime("%Y-%m-%d")
    ctx = moves.market_context(frame, bench, day)
    assert ctx["beta"] == pytest.approx(1.5, abs=0.05)
    assert ctx["label"] == "stock-specific"
    assert ctx["excess_pct"] == pytest.approx(8.0, abs=0.3)
    ctx = moves.market_context(frame, bench, frame.index[291].strftime("%Y-%m-%d"))
    assert ctx["label"] == "mostly market-wide"
    assert moves.market_context(frame, bench.iloc[:-5], frame.index[-1].strftime("%Y-%m-%d")) is None


def test_benchmark_by_listing():
    assert moves.benchmark_for("MSFT") == ("^GSPC", "S&P 500")
    assert moves.benchmark_for("VWCE.DE") == ("^GDAXI", "DAX")
    assert moves.benchmark_for("ASML.AS")[0] == "^AEX"
    assert moves.benchmark_for("XYZ.MI")[0] == "^GSPC"


# ---------------------------------------------------------------- news helpers


def test_split_publisher_and_dated_feed():
    assert split_publisher("Microsoft jumps 8% - CNBC", "CNBC") == "Microsoft jumps 8%"
    assert split_publisher("No suffix here", "CNBC") == "No suffix here"
    url = dated_google_news_feed(
        ["MSFT", '"Microsoft"'], datetime(2026, 7, 29).date(), datetime(2026, 7, 30).date()
    )
    assert "after%3A2026-07-28" in url and "before%3A2026-07-31" in url


def headline(title: str, published: str = "2026-07-30T07:00:00+00:00", source: str = "Wire") -> dict:
    return {"title": title, "source": source, "link": f"https://x/{len(title)}", "published": published}


NEWS = [
    headline("Windows quality: an update on our commitment", "2026-07-31T07:00:00+00:00"),
    headline("Microsoft's stock rockets 15% after results"),
    headline("Tech stocks rally as Nasdaq gains"),
    headline("Microsoft jumps 8% as it boosts capital spending", "2026-07-29T21:00:00+00:00"),
    headline("Microsoft's stock rockets 15% after results"),  # duplicate
]


def test_rank_prefers_company_price_news_in_window():
    ranked = moves.rank_headlines(NEWS, MSFT, "2026-07-29", "2026-07-30")
    titles = [h["title"] for h in ranked]
    assert titles[:2] == [
        "Microsoft's stock rockets 15% after results",
        "Microsoft jumps 8% as it boosts capital spending",
    ]
    assert titles[-1].startswith("Windows")
    assert len(titles) == 4  # duplicate dropped


def test_earnings_tag_needs_company_and_results_words():
    assert moves.earnings_related([headline("Microsoft profit jumps 31%")], MSFT)
    assert not moves.earnings_related([headline("IREN drops as investors turn to earnings")], MSFT)
    assert not moves.earnings_related([headline("Microsoft Q4 earnings preview")], MSFT, min_hits=2)


# ---------------------------------------------------------------- graph


class FakeLLM:
    def __init__(self, result=None, error: Exception | None = None) -> None:
        self.result, self.error, self.prompts = result, error, []

    def with_structured_output(self, schema):
        return self

    async def ainvoke(self, prompt):
        self.prompts.append(prompt)
        if self.error:
            raise self.error
        return self.result


class Env:
    def __init__(self, monkeypatch, tmp_path) -> None:
        returns = quiet_returns(300)
        returns[290] = 15.5
        self.frame = frame_from_returns(returns, start="2025-08-01")
        self.day = self.frame.index[291].strftime("%Y-%m-%d")
        self.bench = frame_from_returns([r * 0.3 for r in quiet_returns(300, seed=9)], start="2025-08-01")
        self.news = list(NEWS)
        self.feed_calls = 0
        self.llm = FakeLLM(
            moves.MoveExplanation(driver="Results beat; capex raised on AI demand", headline_ids=[2])
        )
        monkeypatch.setattr("pia.store.DB_PATH", tmp_path / "pia.db")
        monkeypatch.setattr(moves, "fetch_feed", self._feed)
        monkeypatch.setattr(moves, "cached_history", self._history)
        monkeypatch.setattr(moves, "get_llm", lambda **kw: self.llm)

    async def _feed(self, url, window_hours=24):
        assert window_hours is None
        self.feed_calls += 1
        return self.news

    async def _history(self, symbol):
        return self.bench

    async def explain(self):
        return await moves.explain_move(MSFT, self.day, 15.5, self.frame)


@pytest.fixture
def env(monkeypatch, tmp_path) -> Env:
    return Env(monkeypatch, tmp_path)


async def test_explains_with_cited_headlines_first(env):
    result = await env.explain()
    assert result["driver"] == "Results beat; capex raised on AI demand"
    assert result["driver_status"] == "ok"
    assert result["headlines"][0]["title"] == "Microsoft jumps 8% as it boosts capital spending"  # cited #2
    assert result["market"]["name"] == "S&P 500" and result["market"]["label"] == "stock-specific"
    assert result["earnings"] is False  # cited headline is about capex, not results
    assert (
        "+15.5%" in env.llm.prompts[0] and "1. [2026-07-30] Microsoft's stock rockets" in env.llm.prompts[0]
    )


async def test_cache_hit_skips_fetch_and_llm(env):
    await env.explain()
    await env.explain()
    assert env.feed_calls == 1 and len(env.llm.prompts) == 1


async def test_recent_move_cache_expires(env, monkeypatch):
    await env.explain()
    stored, _ = moves.store.get_move_explanation("MSFT", env.day)
    stale = datetime.now(UTC) - moves.FRESH_TTL - timedelta(minutes=1)
    monkeypatch.setattr(moves.store, "get_move_explanation", lambda t, d: (stored, stale))
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    assert not moves._fresh(today, stale, datetime.now(UTC))
    assert moves._fresh("2020-01-02", stale, datetime.now(UTC))  # old moves are settled


async def test_no_catalyst(env):
    env.llm = FakeLLM(moves.MoveExplanation(driver=None, headline_ids=[1]))
    result = await env.explain()
    assert result["driver"] is None and result["driver_status"] == "none"
    assert len(result["headlines"]) == 3  # still shows the most relevant headlines


async def test_llm_failure_falls_back_and_is_not_cached(env):
    env.llm = FakeLLM(error=RuntimeError("connection refused"))
    result = await env.explain()
    assert result["driver_status"] == "unavailable" and result["headlines"]
    assert moves.store.get_move_explanation("MSFT", env.day) is None


async def test_no_headlines_skips_llm(env):
    env.news = []
    result = await env.explain()
    assert result["driver_status"] == "none" and result["headlines"] == []
    assert env.llm.prompts == []


# ---------------------------------------------------------------- endpoint


def test_move_endpoint_validates_ticker_and_day(monkeypatch, tmp_path):
    from pia.web import app as web_app

    frame = frame_from_returns(quiet_returns(100))

    async def history(symbol):
        return frame

    monkeypatch.setattr(web_app, "load_watchlist", lambda: [MSFT])
    monkeypatch.setattr(web_app, "cached_history", history)
    client = TestClient(web_app.create_app())
    assert client.get("/api/chart/TSLA/moves/2025-03-03").status_code == 404
    response = client.get(f"/api/chart/MSFT/moves/{frame.index[50]:%Y-%m-%d}")
    assert response.status_code == 404 and "No notable move" in response.json()["detail"]
