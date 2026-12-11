from datetime import date

import pandas as pd
import pytest

from pia.tools.analysts import fetch_analyst_view, parse_analyst_view

RECS = pd.DataFrame(
    [
        {"period": "0m", "strongBuy": 10, "buy": 18, "hold": 5, "sell": 1, "strongSell": 0},
        {"period": "-1m", "strongBuy": 9, "buy": 17, "hold": 6, "sell": 1, "strongSell": 1},
    ]
)
TARGETS = {"current": 682.0, "mean": 810.0, "low": 600.0, "high": 1000.0, "median": 800.0}
GRADES = pd.DataFrame(
    {"Firm": ["A", "B", "C", "D"], "Action": ["up", "up", "down", "main"]},
    index=pd.to_datetime(["2026-12-01", "2026-11-25", "2026-12-05", "2026-12-08"]),
)


def test_parse_full_coverage():
    view = parse_analyst_view(RECS, TARGETS, GRADES, today=date(2026, 12, 11))
    assert view is not None
    assert (view.buys, view.hold, view.sells, view.total) == (28, 5, 1, 34)
    assert view.target_mean == 810.0
    assert (view.upgrades_30d, view.downgrades_30d) == (2, 1)
    assert view.consensus == pytest.approx((20 + 18 - 1) / 68)


def test_old_rating_changes_are_ignored():
    view = parse_analyst_view(RECS, TARGETS, GRADES, today=date(2027, 3, 1))
    assert view is not None
    assert (view.upgrades_30d, view.downgrades_30d) == (0, 0)


def test_no_coverage_returns_none():
    assert parse_analyst_view(pd.DataFrame(), {}, None) is None
    thin = pd.DataFrame([{"period": "0m", "strongBuy": 0, "buy": 1, "hold": 0, "sell": 0, "strongSell": 0}])
    assert parse_analyst_view(thin, {"mean": None}, None) is None


async def test_funds_skip_the_network():
    assert await fetch_analyst_view("VWCE.DE", "etf") is None
    assert await fetch_analyst_view("SGLN.L", "etc") is None
