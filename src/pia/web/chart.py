"""Price-history series for the dashboard chart: daily close plus EMA 50 / 200."""

from __future__ import annotations

import math
import time

import pandas as pd

from pia.tools.technicals import ema
from pia.tools.yfinance_tool import fetch_ohlcv

RANGES: dict[str, int] = {"1m": 21, "3m": 63, "6m": 126, "1y": 252}
CACHE_TTL_S = 15 * 60
# 2y of history so EMA 200 is warmed up across the whole 1y window.
_FETCH_PERIOD = "2y"
_cache: dict[str, tuple[float, pd.DataFrame]] = {}


def _round(value: float) -> float | None:
    return None if value is None or math.isnan(value) else round(float(value), 4)


def build_series(frame: pd.DataFrame, range_key: str) -> list[dict]:
    """Last N sessions of close / EMA50 / EMA200 (EMAs computed on the full frame)."""
    close = frame["close"].astype(float)
    e50, e200 = ema(close, 50), ema(close, 200)
    # Hide EMAs until they have a full window of data behind them.
    e50 = e50.where(close.expanding().count() >= 50)
    e200 = e200.where(close.expanding().count() >= 200)
    tail = slice(-RANGES[range_key], None)
    return [
        {"d": idx.strftime("%Y-%m-%d"), "c": _round(c), "e50": _round(a), "e200": _round(b)}
        for idx, c, a, b in zip(
            close.index[tail], close.iloc[tail], e50.iloc[tail], e200.iloc[tail], strict=True
        )
    ]


async def _history(ticker: str) -> pd.DataFrame | None:
    hit = _cache.get(ticker)
    if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
        return hit[1]
    frame = await fetch_ohlcv(ticker, period=_FETCH_PERIOD)
    if frame is not None and not frame.empty:
        _cache[ticker] = (time.monotonic(), frame)
    return frame


async def chart_payload(ticker: str, range_key: str) -> dict | None:
    """JSON payload for /api/chart, or None when Yahoo has no history for the symbol."""
    frame = await _history(ticker)
    if frame is None or frame.empty:
        return None
    return {"ticker": ticker, "range": range_key, "points": build_series(frame, range_key)}
