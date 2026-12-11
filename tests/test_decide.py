"""Golden cases for the deterministic decision engine."""

from pia.decide import decide
from pia.models import AnalystView, Evidence, NewsView, TechnicalView


def stock(technical: TechnicalView, analysts: AnalystView | None, news: NewsView | None = None) -> Evidence:
    return Evidence(
        ticker="ASML",
        name="ASML Holding",
        asset_class="stock",
        currency="EUR",
        technical=technical,
        analysts=analysts,
        news=news or NewsView(),
    )


def fund(technical: TechnicalView, asset_class: str = "etf") -> Evidence:
    return Evidence(ticker="VWCE", asset_class=asset_class, currency="EUR", technical=technical)


STRONG_CONSENSUS = AnalystView(strong_buy=10, buy=18, hold=5, sell=1, target_mean=810.0, upgrades_30d=2)
BEARISH_STREET = AnalystView(buy=9, hold=10, sell=10, strong_sell=4, target_mean=310.0, downgrades_30d=2)


def test_strong_consensus_oversold_in_uptrend_is_high_confidence_buy():
    t = TechnicalView(
        price=682, rsi=31, macd_above_signal=True, ema50=670, ema200=620, atr=26, pct_from_high=-9
    )
    call = decide(stock(t, STRONG_CONSENSUS))
    assert call.action == "BUY"
    assert call.confidence == "High"
    assert call.target == 810.0 and call.upside_pct == 18.8
    assert call.stop == 630.0  # price - 2 * ATR
    assert "28/34 analysts Buy" in call.reasons
    assert len(call.reasons) <= 3


def test_downgrades_below_ema50_is_sell():
    t = TechnicalView(price=412, rsi=44, macd_cross="bear", ema50=440, ema200=430, atr=18, pct_from_high=-22)
    call = decide(
        stock(t, BEARISH_STREET, NewsView(sentiment=-0.5, headlines=4, risk="Delivery miss (1d ago)"))
    )
    assert call.action in {"SELL", "TRIM"}
    assert call.stop is None
    assert call.upside_pct is not None and call.upside_pct < -20
    assert "2 downgrades in 30d" in call.reasons
    assert call.risk == "Delivery miss (1d ago)"


def test_etf_pullback_in_uptrend_is_buy_without_target():
    t = TechnicalView(
        price=131, rsi=41, macd_above_signal=False, ema50=129, ema200=120, atr=1.5, pct_from_high=-4
    )
    call = decide(fund(t))
    assert call.action == "BUY"
    assert call.target is None and call.upside_pct is None
    assert any(r.startswith("pullback in uptrend") for r in call.reasons)


def test_etf_steady_uptrend_without_pullback_is_hold():
    t = TechnicalView(price=135, rsi=60, macd_above_signal=True, ema50=129, ema200=120, pct_from_high=-0.5)
    assert decide(fund(t)).action == "HOLD"


def test_overheated_stock_is_trim():
    t = TechnicalView(
        price=900, rsi=80, macd_above_signal=True, ema50=760, ema200=700, pct_from_high=0, return_1m_pct=22
    )
    call = decide(stock(t, AnalystView(buy=10, hold=10, target_mean=880.0)))
    assert call.action == "TRIM"


def test_etc_ignores_analyst_data():
    t = TechnicalView(price=40, rsi=50, ema50=40.5, ema200=39)
    evidence = fund(t, "etc").model_copy(update={"analysts": STRONG_CONSENSUS})
    call = decide(evidence)
    assert call.target is None
    assert not any("analysts" in r for r in call.reasons)


def test_missing_data_is_low_confidence_hold():
    call = decide(stock(TechnicalView(price=10.0), None))
    assert (call.action, call.confidence, call.reasons) == ("HOLD", "Low", [])


def test_bearish_consensus_is_worded_as_sells():
    t = TechnicalView(price=412, rsi=44, macd_cross="bear", ema50=440, ema200=430, pct_from_high=-22)
    call = decide(stock(t, BEARISH_STREET))
    assert "14/33 analysts Sell" in call.reasons
    assert not any(r.endswith("analysts Buy") for r in call.reasons)


def test_plain_downtrend_stays_hold():
    # Below both averages, but momentum is neutral: no confirmation -> HOLD.
    t = TechnicalView(price=90, rsi=38, macd_above_signal=False, ema50=95, ema200=100, pct_from_high=-18)
    call = decide(fund(t))
    assert call.action == "HOLD"
    assert "< EMA50" in call.reasons


def test_downtrend_confirmed_by_momentum_is_trim():
    # Fading momentum (RSI 58, MACD under signal) confirms the downtrend.
    t = TechnicalView(price=90, rsi=58, macd_above_signal=False, ema50=95, ema200=100, pct_from_high=-18)
    call = decide(fund(t))
    assert call.action == "TRIM"
    assert call.reasons[:2] == ["< EMA50", "trend ↓"]


def test_downtrend_with_bearish_cross_is_sell():
    t = TechnicalView(price=90, rsi=52, macd_cross="bear", ema50=95, ema200=100, pct_from_high=-18)
    call = decide(fund(t))
    assert call.action == "SELL"
    assert call.reasons[0] == "MACD bearish cross"


def test_bullish_street_with_neutral_chart_is_med_buy():
    # Live MSFT, 11 Dec 2026: 55/58 Buy, +44% target, oversold after a -15% month.
    street = AnalystView(strong_buy=14, buy=41, hold=3, target_mean=636.55)
    t = TechnicalView(
        price=440.58,
        rsi=32.0,
        macd_above_signal=False,
        ema50=493.9,
        ema200=470.7,
        atr=15.9,
        pct_from_high=-20.6,
        return_1m_pct=-15.3,
    )
    call = decide(stock(t, street))
    assert (call.action, call.confidence) == ("BUY", "Med")
    assert call.reasons[:2] == ["target +44%", "55/58 analysts Buy"]


def test_low_confidence_call_is_demoted_to_hold(monkeypatch):
    t = TechnicalView(
        price=682, rsi=31, macd_above_signal=True, ema50=670, ema200=620, atr=26, pct_from_high=-9
    )
    monkeypatch.setattr("pia.decide._confidence", lambda *a: "Low")
    assert decide(stock(t, STRONG_CONSENSUS), demote_low_confidence=False).action == "BUY"
    demoted = decide(stock(t, STRONG_CONSENSUS))
    assert (demoted.action, demoted.stop) == ("HOLD", None)
