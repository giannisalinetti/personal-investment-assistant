import numpy as np
import pandas as pd
import pytest

from pia.tools import technicals as tech


def _frame(n: int = 300, seed: int = 7, drift: float = 0.0005) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.015, n)))
    high = close * (1 + rng.uniform(0, 0.01, n))
    low = close * (1 - rng.uniform(0, 0.01, n))
    index = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({"open": close, "high": high, "low": low, "close": close}, index=index)


def test_matches_pandas_ta_on_latest_values():
    ta = pytest.importorskip("pandas_ta")
    frame = _frame()
    close = frame["close"]
    assert tech.rsi(close).iloc[-1] == pytest.approx(ta.rsi(close, length=14).iloc[-1], rel=1e-2)
    assert tech.ema(close, 50).iloc[-1] == pytest.approx(ta.ema(close, length=50).iloc[-1], rel=1e-3)
    line, signal = tech.macd(close)
    ref = ta.macd(close, fast=12, slow=26, signal=9)
    assert line.iloc[-1] == pytest.approx(ref["MACD_12_26_9"].iloc[-1], rel=1e-2, abs=1e-3)
    assert signal.iloc[-1] == pytest.approx(ref["MACDs_12_26_9"].iloc[-1], rel=1e-2, abs=1e-3)
    ref_atr = ta.atr(frame["high"], frame["low"], close, length=14)
    assert tech.atr(frame).iloc[-1] == pytest.approx(ref_atr.iloc[-1], rel=2e-2)


def test_rsi_bounds_for_monotonic_series():
    up = pd.Series(np.arange(1, 60, dtype=float))
    assert tech.rsi(up).iloc[-1] == 100.0
    assert tech.rsi(up[::-1].reset_index(drop=True)).iloc[-1] == 0.0


def test_technical_view_fields():
    frame = _frame()
    view = tech.technical_view(frame)
    close = frame["close"]
    assert view.price == pytest.approx(close.iloc[-1])
    assert view.ema200 is not None and view.ema50 is not None
    assert view.pct_from_high == pytest.approx((close.iloc[-1] / close.max() - 1) * 100)
    assert view.return_1m_pct == pytest.approx((close.iloc[-1] / close.iloc[-22] - 1) * 100)
    assert view.atr is not None and view.atr > 0
    assert view.vol_ann_pct is not None and view.vol_ann_pct > 0


def test_short_history_leaves_ema200_empty():
    view = tech.technical_view(_frame(n=120))
    assert view.ema200 is None
    assert view.ema50 is not None


def test_macd_cross_detected_on_last_candle():
    # Long decline then a sharp rally flips MACD above its signal at some candle;
    # truncate the frame right at the first bullish cross.
    close = pd.Series(np.r_[np.linspace(120, 80, 80), np.linspace(80, 100, 40)])
    frame = pd.DataFrame({"open": close, "high": close + 0.5, "low": close - 0.5, "close": close})
    line, signal = tech.macd(close)
    diff = line - signal
    cross_at = next(i for i in range(1, len(diff)) if diff[i - 1] <= 0 < diff[i])
    view = tech.technical_view(frame.iloc[: cross_at + 1])
    assert view.macd_cross == "bull"
    assert view.macd_above_signal is True
