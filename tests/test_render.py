from datetime import datetime

from pia import render
from pia.models import ActionCall, AnalystView

WHEN = datetime(2026, 12, 11, 17, 30)


def call(ticker: str, action: str, **kw) -> ActionCall:
    defaults = {"confidence": "Med", "score": 0.0, "price": 100.0, "currency": "EUR"}
    return ActionCall(ticker=ticker, action=action, **(defaults | kw))


ASML = call(
    "ASML",
    "BUY",
    confidence="High",
    score=0.6,
    price=682,
    target=810,
    upside_pct=18.8,
    stop=630,
    analysts=AnalystView(strong_buy=10, buy=18, hold=5, sell=1),
    reasons=["28/34 analysts Buy", "RSI 31 oversold"],
    risk="China export rules (news, 2d ago)",
)
VWCE = call("VWCE", "BUY", score=0.5, price=131, reasons=["pullback in uptrend (-4%)", "trend ↑"])
TSLA = call(
    "TSLA",
    "TRIM",
    price=412,
    currency="USD",
    target=310,
    upside_pct=-24.8,
    reasons=["2 downgrades in 30d", "< EMA50"],
)
HOLDS = [call(t, "HOLD") for t in ("AAPL", "MSFT")]


def test_digest_layout():
    text = render.digest([TSLA, *HOLDS, VWCE, ASML], when=WHEN, previous={"TSLA": "HOLD", "ASML": "BUY"})
    assert text == "\n".join(
        [
            "PIA · Fri 11 Dec · 17:30 · 3 actions",
            "",
            "🟢 BUY",
            "ASML   €682 → €810 (+19%)  conf High",
            "       28/34 analysts Buy · RSI 31 oversold",
            "VWCE   €131  conf Med",
            "       pullback in uptrend (-4%) · trend ↑",
            "",
            "🟠 TRIM (if held)",
            "TSLA   $412 → $310 (-25%)  conf Med  (was HOLD)",
            "       2 downgrades in 30d · < EMA50",
            "",
            "⚪ HOLD  AAPL MSFT",
            "",
            "Not financial advice.",
        ]
    )


def test_digest_with_no_actions():
    text = render.digest(HOLDS, when=WHEN)
    assert text.splitlines()[0] == "PIA · Fri 11 Dec · 17:30 · no actions"
    assert "⚪ HOLD  AAPL MSFT" in text


def test_card_layout():
    text = render.card(ASML, why=["Consensus Buy, 2 upgrades in 30d", "RSI 31: oversold inside uptrend"])
    assert text == "\n".join(
        [
            "ASML — BUY  (confidence: High)",
            "Price €682 · Target €810 (+19%) · Stop €630",
            "Analysts 28 Buy / 5 Hold / 1 Sell",
            "",
            "Why",
            "• Consensus Buy, 2 upgrades in 30d",
            "• RSI 31: oversold inside uptrend",
            "",
            "Risk: China export rules (news, 2d ago)",
            "",
            "Not financial advice.",
        ]
    )


def test_sell_side_card_notes_if_held():
    assert "(Applies if you hold it.)" in render.card(TSLA)


def test_money_formats():
    assert render.money(4.5, "USD") == "$4.50"
    assert render.money(1234.4, "EUR") == "€1,234"
    assert render.money(250, "GBp") == "250p"
    assert render.money(12.3, "SEK") == "12.30 SEK"


def test_telegram_fence_becomes_escaped_pre_block():
    from pia.tools.telegram_format import to_telegram_html

    assert to_telegram_html(render.telegram("a < b\n  c")) == "<pre>a &lt; b\n  c</pre>"


def test_hold_line_marks_changes():
    text = render.digest([call("AAPL", "HOLD"), call("MSFT", "HOLD")], when=WHEN, previous={"AAPL": "BUY"})
    assert "⚪ HOLD  AAPL (was BUY) MSFT" in text


def test_long_tickers_keep_columns_aligned():
    text = render.digest(
        [call("IUSQ.DE", "BUY", reasons=["trend ↑"]), call("MU", "SELL", reasons=["x"])], when=WHEN
    )
    lines = text.splitlines()
    assert "IUSQ.DE €100  conf Med" in lines
    assert "MU      €100  conf Med" in lines
    assert "        trend ↑" in lines


def test_digest_flags_unavailable_tickers():
    text = render.digest([call("AAPL", "HOLD")], when=datetime(2026, 12, 11, 17, 30), unavailable=["ANT"])
    lines = text.splitlines()
    assert lines[-3] == "⚠️ No data  ANT"
    assert lines[-1] == render.DISCLAIMER
