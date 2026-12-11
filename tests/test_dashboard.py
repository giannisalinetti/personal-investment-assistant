"""Dashboard view (rows follow the current watchlist) and chart series."""

from __future__ import annotations

import numpy as np
import pandas as pd

from pia.config import WatchlistEntry
from pia.models import ActionCall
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
