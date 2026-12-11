"""Pure-pandas technical indicators and the TechnicalView used by decide().

Replaces the pandas-ta dependency (RSI, MACD, EMA, ATR on daily candles).
"""

from __future__ import annotations

import math

import pandas as pd

from pia.models import TechnicalView
from pia.tools.risk_metrics import annualized_std_pct, daily_simple_returns

TRADING_DAYS_1M = 21


def ema(series: pd.Series, length: int) -> pd.Series:
    return series.ewm(span=length, adjust=False, min_periods=length).mean()


def rma(series: pd.Series, length: int) -> pd.Series:
    """Wilder's moving average (used by RSI and ATR)."""
    return series.ewm(alpha=1 / length, adjust=False, min_periods=length).mean()


def rsi(close: pd.Series, length: int = 14) -> pd.Series:
    delta = close.diff()
    gain = rma(delta.clip(lower=0), length)
    loss = rma(-delta.clip(upper=0), length)
    rs = gain / loss
    out = 100 - 100 / (1 + rs)
    # No losses in the window -> RSI 100; no gains -> 0.
    return out.where(loss != 0, 100.0).where(gain != 0, 0.0).where(gain.notna())


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[pd.Series, pd.Series]:
    line = ema(close, fast) - ema(close, slow)
    return line, ema(line, signal)


def atr(frame: pd.DataFrame, length: int = 14) -> pd.Series:
    prev_close = frame["close"].shift(1)
    true_range = pd.concat(
        [
            frame["high"] - frame["low"],
            (frame["high"] - prev_close).abs(),
            (frame["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return rma(true_range, length)


def _last(series: pd.Series) -> float | None:
    if series.empty:
        return None
    value = series.iloc[-1]
    if pd.isna(value) or not math.isfinite(float(value)):
        return None
    return float(value)


def technical_view(frame: pd.DataFrame) -> TechnicalView:
    """Summarize a daily OHLCV frame (columns open/high/low/close) into a TechnicalView.

    Use ~1y of candles so EMA200 is available; shorter frames leave it None.
    """
    close = frame["close"].astype(float)
    price = float(close.iloc[-1])

    macd_line, signal_line = macd(close)
    cross: str | None = None
    above: bool | None = None
    if len(close) >= 2 and pd.notna(macd_line.iloc[-1]) and pd.notna(signal_line.iloc[-1]):
        above = bool(macd_line.iloc[-1] > signal_line.iloc[-1])
        prev_diff = macd_line.iloc[-2] - signal_line.iloc[-2]
        if pd.notna(prev_diff):
            if prev_diff <= 0 < macd_line.iloc[-1] - signal_line.iloc[-1]:
                cross = "bull"
            elif prev_diff >= 0 > macd_line.iloc[-1] - signal_line.iloc[-1]:
                cross = "bear"

    high = float(close.max())
    return_1m = None
    if len(close) > TRADING_DAYS_1M:
        base = float(close.iloc[-1 - TRADING_DAYS_1M])
        if base:
            return_1m = (price / base - 1) * 100

    return TechnicalView(
        price=price,
        rsi=_last(rsi(close)),
        macd_cross=cross,  # type: ignore[arg-type]
        macd_above_signal=above,
        ema50=_last(ema(close, 50)),
        ema200=_last(ema(close, 200)),
        atr=_last(atr(frame)),
        pct_from_high=(price / high - 1) * 100 if high else None,
        return_1m_pct=return_1m,
        vol_ann_pct=annualized_std_pct(daily_simple_returns(close)),
        sessions=len(close),
    )
