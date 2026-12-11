"""Price-history series for the dashboard chart: daily close, EMA 50 / 200 and notable moves."""

from __future__ import annotations

import math

import pandas as pd

from pia.tools.technicals import ema
from pia.tools.yfinance_tool import cached_history

RANGES: dict[str, int] = {"1m": 21, "3m": 63, "6m": 126, "1y": 252}

# A "notable move": |daily return| >= max(MOVE_MIN_PCT, MOVE_SIGMAS x trailing 20d stdev).
MOVE_MIN_PCT = 3.0
MOVE_SIGMAS = 2.5
MOVE_VOL_WINDOW = 20
MAX_MOVES = 8
MOVE_SPACING = 3  # sessions between two marked moves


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


def daily_returns_pct(frame: pd.DataFrame) -> pd.Series:
    return frame["close"].astype(float).pct_change() * 100


def candidate_moves(frame: pd.DataFrame) -> pd.Series:
    """Every session whose return clears the move threshold (pct, indexed by date)."""
    returns = daily_returns_pct(frame)
    trailing = returns.rolling(MOVE_VOL_WINDOW, min_periods=MOVE_VOL_WINDOW).std().shift(1)
    threshold = (trailing * MOVE_SIGMAS).clip(lower=MOVE_MIN_PCT).fillna(MOVE_MIN_PCT)
    return returns[returns.abs() >= threshold].dropna()


def detect_moves(frame: pd.DataFrame, range_key: str) -> list[dict]:
    """Largest notable moves in the visible range, spaced apart, in date order."""
    visible = frame.index[-RANGES[range_key] :]
    candidates = candidate_moves(frame)
    candidates = candidates[candidates.index.isin(visible)]
    position = {idx: i for i, idx in enumerate(frame.index)}
    picked: list[pd.Timestamp] = []
    for idx in candidates.abs().sort_values(ascending=False).index:
        if len(picked) == MAX_MOVES:
            break
        if all(abs(position[idx] - position[p]) >= MOVE_SPACING for p in picked):
            picked.append(idx)
    return [
        {"d": idx.strftime("%Y-%m-%d"), "pct": round(float(candidates[idx]), 2)} for idx in sorted(picked)
    ]


def move_on(frame: pd.DataFrame, day: str) -> float | None:
    """Return pct for ``day`` (YYYY-MM-DD) if it is a notable move, else None."""
    for idx, pct in candidate_moves(frame).items():
        if idx.strftime("%Y-%m-%d") == day:
            return float(pct)
    return None


async def chart_payload(ticker: str, range_key: str) -> dict | None:
    """JSON payload for /api/chart, or None when Yahoo has no history for the symbol."""
    frame = await cached_history(ticker)
    if frame is None or frame.empty:
        return None
    return {
        "ticker": ticker,
        "range": range_key,
        "points": build_series(frame, range_key),
        "moves": detect_moves(frame, range_key),
    }
