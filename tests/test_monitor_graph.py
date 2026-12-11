"""Monitor graph end to end: real graph + store + state.json, stubbed data/LLM/Telegram."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from pia.config import WatchlistEntry
from pia.graphs import monitor
from pia.models import AnalystView, Evidence, NewsView, TechnicalView

ENTRIES = [
    WatchlistEntry(ticker="ASML", name="ASML Holding", asset_class="stock"),
    WatchlistEntry(ticker="AAPL", name="Apple", asset_class="stock"),
    WatchlistEntry(ticker="VWCE.DE", name="Vanguard FTSE All-World", asset_class="etf"),
]

BUY_TECH = TechnicalView(
    price=682, rsi=31, macd_above_signal=True, ema50=670, ema200=620, atr=26, pct_from_high=-9
)
FLAT_TECH = TechnicalView(price=200, rsi=52, macd_above_signal=True, ema50=199, ema200=190, pct_from_high=-1)
SELL_TECH = TechnicalView(price=180, rsi=52, macd_cross="bear", ema50=195, ema200=200, pct_from_high=-20)
STREET = AnalystView(strong_buy=10, buy=18, hold=5, sell=1, target_mean=810.0, upgrades_30d=2)
BEARS = AnalystView(buy=5, hold=10, sell=10, strong_sell=5, target_mean=150.0, downgrades_30d=2)


class Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
        self.tech = {"ASML": (BUY_TECH, STREET), "AAPL": (FLAT_TECH, None), "VWCE.DE": (FLAT_TECH, None)}
        self.news: dict[str, NewsView] = {}
        self.skipped = False
        self.sent: list[str] = []
        self.state_path = tmp_path / "state.json"

        monkeypatch.setattr("pia.store.DB_PATH", tmp_path / "pia.db")
        monkeypatch.setattr("pia.state_persistence.DATA_DIR", tmp_path)
        monkeypatch.setattr("pia.state_persistence.STATE_PATH", self.state_path)
        monkeypatch.setattr("pia.state_persistence.STATE_TMP_PATH", tmp_path / "state.json.tmp")
        monkeypatch.setattr(monitor, "load_watchlist", lambda: ENTRIES)
        monkeypatch.setattr(monitor, "should_skip_run", lambda entries: (self.skipped, "closed", {}))
        monkeypatch.setattr(monitor, "log_skipped_run", lambda *a, **k: None)
        monkeypatch.setattr(monitor, "assess", self._assess)
        monkeypatch.setattr(monitor, "collect_headlines", self._headlines)
        monkeypatch.setattr(monitor, "score_news", self._score)
        monkeypatch.setattr(monitor, "telegram_configured", lambda: True)
        monkeypatch.setattr(monitor, "send_telegram_message", self._send)
        monkeypatch.setattr(monitor, "email_configured", lambda: False)

    async def _assess(self, entry):
        technical, analysts = self.tech[entry.ticker]
        return (
            Evidence(
                ticker=entry.ticker,
                name=entry.name,
                asset_class=entry.asset_class,
                currency="EUR",
                technical=technical,
                analysts=analysts,
            ),
            None,
        )

    async def _headlines(self, entries):
        return {t: [{"title": f"{t} news", "published": None}] for t in self.news}, []

    async def _score(self, headlines, entries):
        return dict(self.news), []

    async def _send(self, text: str) -> None:
        self.sent.append(text)

    def saved(self) -> dict:
        return json.loads(self.state_path.read_text(encoding="utf-8"))


@pytest.fixture
def h(monkeypatch, tmp_path) -> Harness:
    return Harness(monkeypatch, tmp_path)


def test_plan_digest_rules():
    calls = [SimpleNamespace(ticker="A"), SimpleNamespace(ticker="B")]
    assert monitor.plan_digest("manual", calls, {}) == calls
    assert monitor.plan_digest("manual", calls, {}, notify=False) is None
    assert monitor.plan_digest("end_of_day", calls, {}) == calls
    assert monitor.plan_digest("midday", calls, {}) is None
    assert monitor.plan_digest("pre_market", calls, {"B": "HOLD"}) == [calls[1]]


async def test_manual_run_sends_full_digest_and_persists(h):
    result = await monitor.run_monitor(run_type="manual")
    assert [c.action for c in result["calls"]] == ["BUY", "HOLD", "HOLD"]
    assert result["notified"] is True
    assert len(h.sent) == 1 and h.sent[0].startswith("```\nPIA ·")
    assert "ASML" in h.sent[0] and "⚪ HOLD  AAPL VWCE.DE" in h.sent[0]

    doc = h.saved()
    assert doc["version"] == 2 and doc["notified"] is True
    assert [c["ticker"] for c in doc["calls"]] == ["ASML", "AAPL", "VWCE.DE"]
    assert doc["details"]["ASML"]["technical"]["rsi"] == 31
    # Legacy shape kept for the current Advisor.
    assert doc["signals"][0] == {
        "ticker": "ASML",
        "asset_class": "stock",
        "signal": "BUY",
        "confidence": "HIGH",
        "strength": doc["calls"][0]["score"],
        "rationale": " · ".join(doc["calls"][0]["reasons"]),
    }


async def test_scheduled_runs_only_send_changes(h):
    await monitor.run_monitor(run_type="manual", notify=False)  # baseline, quiet
    assert h.sent == []

    await monitor.run_monitor(run_type="midday")
    assert h.sent == []  # nothing changed

    h.tech["AAPL"] = (SELL_TECH, BEARS)
    result = await monitor.run_monitor(run_type="midday")
    assert result["changed"] == {"AAPL": "HOLD"}
    assert len(h.sent) == 1
    message = h.sent[0]
    assert "AAPL" in message and "(was HOLD)" in message
    assert "ASML" not in message and "VWCE.DE" not in message


async def test_end_of_day_always_sends(h):
    await monitor.run_monitor(run_type="manual", notify=False)
    await monitor.run_monitor(run_type="end_of_day")
    assert len(h.sent) == 1 and "ASML" in h.sent[0]


async def test_manual_run_always_notifies_even_without_changes(h):
    await monitor.run_monitor(run_type="manual")
    await monitor.run_monitor(run_type="manual")
    assert len(h.sent) == 2


async def test_skipped_scheduled_run_keeps_previous_analysis(h):
    await monitor.run_monitor(run_type="manual", notify=False)
    h.skipped = True
    result = await monitor.run_monitor(run_type="pre_market")
    assert result["skipped"] is True and "calls" not in result
    doc = h.saved()
    assert doc["skipped"] is True and doc["run_type"] == "pre_market"
    assert [c["ticker"] for c in doc["calls"]] == ["ASML", "AAPL", "VWCE.DE"]
    assert h.sent == []


async def test_news_is_joined_into_calls(h):
    h.news = {"ASML": NewsView(sentiment=-0.6, headlines=2, risk="China export rules (2d ago)")}
    result = await monitor.run_monitor(run_type="manual")
    asml = result["calls"][0]
    assert asml.risk == "China export rules (2d ago)"
    assert h.saved()["details"]["ASML"]["headlines"] == [
        {"title": "ASML news", "source": None, "link": None, "published": None}
    ]


async def test_unassessable_ticker_is_flagged_in_full_digest_only(h, monkeypatch):
    bogus = WatchlistEntry(ticker="ZZZQ", name="Not a listing", asset_class="stock")
    monkeypatch.setattr(monitor, "load_watchlist", lambda: [*ENTRIES, bogus])
    real_assess = h._assess

    async def assess(entry):
        if entry.ticker == "ZZZQ":
            return None, "ZZZQ: no price history"
        return await real_assess(entry)

    monkeypatch.setattr(monitor, "assess", assess)

    result = await monitor.run_monitor(run_type="manual")
    assert "⚠️ No data  ZZZQ" in result["digest"]
    assert "⚠️ No data  ZZZQ" in h.sent[0]
    assert "ZZZQ: no price history" in h.saved()["errors"]

    h.tech["AAPL"] = (SELL_TECH, BEARS)
    await monitor.run_monitor(run_type="midday")
    assert len(h.sent) == 2 and "ZZZQ" not in h.sent[1]  # change-only messages stay focused
