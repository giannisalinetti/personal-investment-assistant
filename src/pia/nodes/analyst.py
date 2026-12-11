"""Legacy rule-based technical signal, used only by advisor_on_demand until Phase 4.

The Monitor now uses pia.decide; this module goes away with the Advisor rewrite.
"""

from __future__ import annotations

CONFIDENCE_HIGH = 0.75
CONFIDENCE_MEDIUM = 0.55
SIGNAL_THRESHOLD = 0.5


def compute_technical_signal(
    ticker: str,
    *,
    bullish: list[str],
    bearish: list[str],
    news_sentiment: float | None = None,
    asset_class: str = "stock",
) -> dict:
    """Compute BUY/SELL/HOLD/WATCH from indicator confirmations."""
    bullish_count = len(bullish)
    bearish_count = len(bearish)
    confirming_count = max(bullish_count, bearish_count)
    technical_score = min(1.0, confirming_count * 0.25)

    if news_sentiment is None:
        normalized_news = 0.5
    else:
        normalized_news = (news_sentiment + 1) / 2

    strength = (technical_score * 0.7) + (normalized_news * 0.3)

    if bullish_count >= 2 and strength >= SIGNAL_THRESHOLD:
        signal = "BUY"
    elif bearish_count >= 2 and strength >= SIGNAL_THRESHOLD:
        signal = "SELL"
    elif bullish_count + bearish_count == 1:
        signal = "WATCH"
    else:
        signal = "HOLD"

    if strength >= CONFIDENCE_HIGH:
        confidence = "HIGH"
    elif strength >= CONFIDENCE_MEDIUM:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    if bullish and bearish:
        rationale = f"Bullish: {', '.join(bullish)}; Bearish: {', '.join(bearish)}"
    elif bullish:
        rationale = "; ".join(bullish)
    elif bearish:
        rationale = "; ".join(bearish)
    else:
        rationale = "No confirming signals"

    if news_sentiment is not None:
        rationale = f"{rationale}; News sentiment: {news_sentiment:+.1f}"

    return {
        "ticker": ticker,
        "asset_class": asset_class,
        "signal": signal,
        "strength": round(strength, 3),
        "rationale": rationale,
        "confidence": confidence,
        "bullish_count": bullish_count,
        "bearish_count": bearish_count,
    }
