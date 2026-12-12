"""Dashboard view (rows follow the current watchlist) and chart series."""

from __future__ import annotations

import numpy as np
import pandas as pd

from pia.config import WatchlistEntry
from pia.models import ActionCall
from pia.web import chart
from pia.web.chart import RANGES, build_series
from pia.web.state_view import build_dashboard_view


def _doc(*calls: ActionCall, errors: list[str] | None = None) -> dict:
    return {
        "version": 2,
        "last_run": "2026-12-11T17:30:00+00:00",
        "run_type": "manual",
        "calls": [c.model_dump(mode="json") for c in calls],
        "errors": errors or [],
    }


def _call(ticker: str, action: str = "HOLD", **kw) -> ActionCall:
    return ActionCall(
        ticker=ticker,
        name=ticker,
        asset_class="stock",
        action=action,
        confidence="Med",
        score=0.1,
        price=100.0,
        currency="USD",
        **kw,
    )


def _entry(ticker: str) -> WatchlistEntry:
    return WatchlistEntry(ticker=ticker, name=f"{ticker} Inc", asset_class="stock")


def _rows(view: dict) -> dict[str, dict]:
    return {r["ticker"]: r for s in view["sections"] for r in s["rows"]}


def test_rows_follow_current_watchlist():
    doc = _doc(_call("AAPL"), _call("OLD"), errors=["ANT: no price history"])
    view = build_dashboard_view(doc, [_entry("AAPL"), _entry("ANT"), _entry("NEWCO")])
    rows = _rows(view)

    assert set(rows) == {"AAPL", "ANT", "NEWCO"}  # OLD was removed in Settings
    assert "status" not in rows["AAPL"]
    assert rows["ANT"]["status"] == "nodata"
    assert rows["NEWCO"]["status"] == "pending"
    assert view["watchlist_count"] == 3
    assert view["watchlist_counts"]["stock"] == 3


def test_rows_carry_numeric_levels_for_the_chart():
    view = build_dashboard_view(_doc(_call("MSFT", "BUY", target=637.0, stop=408.0)), [_entry("MSFT")])
    assert _rows(view)["MSFT"]["levels"] == {"currency": "USD", "target": 637.0, "stop": 408.0}


def _frame(n: int) -> pd.DataFrame:
    index = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"close": np.linspace(100, 200, n)}, index=index)


def test_chart_series_slices_range_and_warms_up_emas():
    frame = _frame(300)
    points = build_series(frame, "1y")
    assert len(points) == RANGES["1y"]
    assert points[-1]["d"] == frame.index[-1].strftime("%Y-%m-%d")
    assert points[-1]["c"] == 200.0
    # 300 sessions: EMA200 becomes available at session 200 -> index 151 of the last 252.
    assert points[150]["e200"] is None and points[151]["e200"] is not None
    # Window starts at index 48 (49 sessions behind it); EMA50 needs 50 -> only the first point is blank.
    assert points[0]["e50"] is None and all(p["e50"] is not None for p in points[1:])


def test_chart_series_short_history():
    points = build_series(_frame(40), "3m")
    assert len(points) == 40
    assert all(p["e50"] is None and p["e200"] is None for p in points)


def _bars(days: list[str], per_day: int = 78) -> pd.DataFrame:
    index = pd.DatetimeIndex(
        [
            ts
            for d in days
            for ts in pd.date_range(f"{d} 09:30", periods=per_day, freq="5min", tz="America/New_York")
        ]
    )
    return pd.DataFrame({"close": np.linspace(100, 110, len(index))}, index=index)


def test_intraday_series_keeps_last_sessions():
    bars = _bars(["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"])
    day = chart.build_intraday_series(bars, 1)
    assert len(day) == 78 and {p["d"] for p in day} == {"2026-12-11"}
    assert day[0]["t"] == "2026-12-11T09:30" and day[-1]["t"] == "2026-12-11T15:55"
    assert day[0]["e50"] is None
    assert len(chart.build_intraday_series(bars, 5)) == 5 * 78


async def test_intraday_payload_marks_daily_moves_on_visible_days(monkeypatch):
    returns = list(np.random.default_rng(1).normal(0, 0.5, 120))
    returns[-1] = 7.0  # big move on the last session
    close = 100 * np.cumprod([1.0, *[1 + r / 100 for r in returns]])
    daily = pd.DataFrame({"close": close}, index=pd.bdate_range(end="2026-12-11", periods=len(close)))

    async def history(ticker):
        return daily

    calls = []

    async def intraday(ticker, interval):
        calls.append(interval)
        bars = _bars(["2026-12-10", "2026-12-11"])
        bars.attrs["previous_close"] = quoted
        return bars

    quoted = None

    monkeypatch.setattr(chart, "cached_history", history)
    monkeypatch.setattr(chart, "cached_intraday", intraday)
    payload = await chart.chart_payload("MSFT", "1d")
    assert payload["intraday"] is True and len(payload["points"]) == 78
    assert [m["d"] for m in payload["moves"]] == ["2026-12-11"]
    assert payload["prev_close"] == round(float(daily["close"].iloc[-2]), 4)  # no quote: daily candle
    quoted = 706.38
    assert (await chart.chart_payload("MSFT", "1d"))["prev_close"] == 706.38  # broker-quoted close wins
    week = await chart.chart_payload("MSFT", "1w")
    assert len(week["points"]) == 2 * 78  # only two sessions of bars available
    assert "prev_close" not in week
    assert calls[:2] == ["1m", "1m"] and calls[2] == "5m"  # 1D uses 1-minute bars, 1W 5-minute
    assert (await chart.chart_payload("MSFT", "1m"))["intraday"] is False


def test_rows_carry_card_fields():
    call = _call("MSFT", "BUY", target=637.0, upside_pct=45.0, reasons=["target +45%", "55/58 analysts Buy"])
    row = _rows(build_dashboard_view(_doc(call), [_entry("MSFT")]))["MSFT"]
    assert row["price_now"] == "$100"
    assert row["target_label"] == "$637"
    assert row["upside_pct"] == 45.0
    assert row["reasons_list"] == ["target +45%", "55/58 analysts Buy"]


def test_view_counts_actions_and_labels_the_run():
    doc = _doc(_call("MSFT", "BUY"), _call("AAPL"), _call("IBM"), _call("MU", "TRIM"))
    entries = [_entry(t) for t in ("MSFT", "AAPL", "IBM", "MU")]
    view = build_dashboard_view(doc, entries)
    assert view["action_counts"] == {"BUY": 1, "HOLD": 2, "TRIM": 1}
    assert view["actions"] == 2
    assert view["last_run_at"] == "2026-12-11T17:30:00+00:00"
    assert view["last_run_label"]  # human-readable, in the configured timezone


def test_run_time_label_is_readable():
    from pia.web.state_view import run_time_label

    assert run_time_label("2026-12-12T20:52:50.177873+00:00", "UTC") == "12 Dec, 20:52"
    assert run_time_label("2026-12-12T20:52:50+00:00", "Europe/Rome") == "12 Dec, 21:52"
    assert run_time_label(None) is None
    assert run_time_label("not a date") == "not a date"


async def test_sparklines_skip_tickers_without_history(monkeypatch):
    async def history(ticker):
        return _frame(100) if ticker == "MSFT" else None

    monkeypatch.setattr(chart, "cached_history", history)
    previews = await chart.sparklines(["MSFT", "GONE"])
    assert set(previews) == {"MSFT"}
    msft = previews["MSFT"]
    assert msft["sessions"] == chart.SPARK_SESSIONS == len(msft["c"])
    assert msft["chg_pct"] > 0  # the test frame rises steadily
