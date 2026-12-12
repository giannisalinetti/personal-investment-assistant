"""Price-history series for the dashboard chart: daily close, EMA 50 / 200 and notable moves."""

from __future__ import annotations

import asyncio
import math

import pandas as pd

from pia.tools.technicals import ema
from pia.tools.yfinance_tool import cached_history, cached_intraday

# Daily ranges: number of sessions shown. Intraday ranges: sessions of 5-minute bars.
DAILY_RANGES: dict[str, int] = {"1m": 21, "3m": 63, "6m": 126, "1y": 252}
INTRADAY_RANGES: dict[str, int] = {"1d": 1, "1w": 5}
# 1D matches broker day charts (1-minute bars); 1W stays readable at 5 minutes.
INTRADAY_INTERVALS: dict[str, str] = {"1d": "1m", "1w": "5m"}
RANGES: dict[str, int] = INTRADAY_RANGES | DAILY_RANGES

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


def build_intraday_series(frame: pd.DataFrame, sessions: int) -> list[dict]:
    """5-minute closes of the last ``sessions`` trading days; ``t`` is exchange-local time."""
    days = sorted(set(frame.index.date))[-sessions:]
    visible = frame[pd.Index(frame.index.date).isin(days)]
    return [
        {
            "d": idx.strftime("%Y-%m-%d"),
            "t": idx.strftime("%Y-%m-%dT%H:%M"),
            "c": _round(c),
            "e50": None,
            "e200": None,
        }
        for idx, c in zip(visible.index, visible["close"].astype(float), strict=True)
    ]


def previous_close(frame: pd.DataFrame, day: str) -> float | None:
    """Last daily close before ``day`` (the 1D chart's reference line)."""
    before = frame[[idx.strftime("%Y-%m-%d") < day for idx in frame.index]]
    return _round(float(before["close"].iloc[-1])) if not before.empty else None


def daily_returns_pct(frame: pd.DataFrame) -> pd.Series:
    return frame["close"].astype(float).pct_change() * 100


def candidate_moves(frame: pd.DataFrame) -> pd.Series:
    """Every session whose return clears the move threshold (pct, indexed by date)."""
    returns = daily_returns_pct(frame)
    trailing = returns.rolling(MOVE_VOL_WINDOW, min_periods=MOVE_VOL_WINDOW).std().shift(1)
    threshold = (trailing * MOVE_SIGMAS).clip(lower=MOVE_MIN_PCT).fillna(MOVE_MIN_PCT)
    return returns[returns.abs() >= threshold].dropna()


def detect_moves(frame: pd.DataFrame, range_key: str, *, days: set[str] | None = None) -> list[dict]:
    """Largest notable moves in the visible range (or on ``days``), spaced apart, in date order."""
    if days is not None:
        visible = frame.index[[idx.strftime("%Y-%m-%d") in days for idx in frame.index]]
    else:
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
    if range_key in INTRADAY_RANGES:
        bars = await cached_intraday(ticker, INTRADAY_INTERVALS[range_key])
        if bars is None or bars.empty:
            return None
        points = build_intraday_series(bars, INTRADAY_RANGES[range_key])
        # Daily moves still apply: mark the visible days that were notable moves.
        moves = detect_moves(frame, range_key, days={p["d"] for p in points})
        payload = {"ticker": ticker, "range": range_key, "intraday": True, "points": points, "moves": moves}
        if range_key == "1d" and points:
            # 1D is the latest session: Yahoo's quoted previous close is what brokers show.
            quoted = bars.attrs.get("previous_close")
            payload["prev_close"] = _round(quoted) if quoted else previous_close(frame, points[0]["d"])
        return payload
    return {
        "ticker": ticker,
        "range": range_key,
        "intraday": False,
        "points": build_series(frame, range_key),
        "moves": detect_moves(frame, range_key),
    }


SPARK_SESSIONS = 63  # about 3 months of daily closes


async def sparkline(ticker: str) -> dict | None:
    """Last ~3 months of closes for a card preview, or None without history."""
    frame = await cached_history(ticker)
    if frame is None or frame.empty:
        return None
    close = frame["close"].astype(float).dropna().iloc[-SPARK_SESSIONS:]
    if len(close) < 2:
        return None
    first, last = float(close.iloc[0]), float(close.iloc[-1])
    return {
        "c": [_round(v) for v in close],
        "sessions": len(close),
        "chg_pct": round((last / first - 1) * 100, 1) if first else None,
    }


async def sparklines(tickers: list[str]) -> dict[str, dict]:
    """Card previews for every ticker that has history (fetched concurrently, cached)."""
    results = await asyncio.gather(*(sparkline(t) for t in tickers), return_exceptions=True)
    return {t: r for t, r in zip(tickers, results, strict=True) if isinstance(r, dict)}
