"""OHLCV fetch: prefer a venue with full history, but keep short histories (recent IPOs)."""

from __future__ import annotations

from typing import ClassVar

import pandas as pd

from pia.tools import yfinance_tool


def _history(n: int) -> pd.DataFrame:
    index = pd.bdate_range("2026-11-19", periods=n)
    return pd.DataFrame({"Open": 1.0, "High": 1.0, "Low": 1.0, "Close": 1.0, "Volume": 1.0}, index=index)


class FakeTicker:
    lengths: ClassVar[dict[str, int]] = {}

    def __init__(self, symbol: str) -> None:
        self.symbol = symbol

    def history(self, **_kw) -> pd.DataFrame:
        n = self.lengths.get(self.symbol, 0)
        return _history(n) if n else pd.DataFrame()


def _fetch(monkeypatch, lengths: dict[str, int], ticker: str) -> pd.DataFrame | None:
    FakeTicker.lengths = lengths
    monkeypatch.setattr(yfinance_tool.yf, "Ticker", FakeTicker)
    return yfinance_tool._fetch_ohlcv_sync(ticker)


def test_recent_listing_keeps_short_history(monkeypatch):
    frame = _fetch(monkeypatch, {"ANT": 16}, "ANT")
    assert frame is not None and len(frame) == 16


def test_prefers_venue_with_full_history(monkeypatch):
    frame = _fetch(monkeypatch, {"VWCE": 5, "VWCE.DE": 400}, "VWCE")
    assert frame is not None and len(frame) == 400


def test_no_data_returns_none(monkeypatch):
    assert _fetch(monkeypatch, {}, "NOTAREAL1") is None
    assert _fetch(monkeypatch, {"ONE": 1}, "ONE") is None
