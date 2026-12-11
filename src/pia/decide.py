"""Deterministic decision engine: Evidence -> ActionCall (BUY / HOLD / TRIM / SELL).

Pure and side-effect free so every rule is unit-testable; the LLM never picks the
action or invents levels. Each component scores in [-1, 1] and contributes short,
templated reasons; weights are renormalized over the components that have data.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pia.models import Action, ActionCall, AnalystView, Confidence, Evidence, NewsView, TechnicalView

WEIGHTS: dict[str, dict[str, float]] = {
    "stock": {"analysts": 0.40, "technical": 0.30, "trend": 0.15, "news": 0.15},
    "etf": {"technical": 0.35, "trend": 0.45, "news": 0.20},
    "etc": {"technical": 0.35, "trend": 0.45, "news": 0.20},
}

BUY_AT = 0.35
SELL_AT = -0.45
TRIM_AT = -0.20
# A TRIM needs this many bearish components: a plain downtrend alone stays HOLD.
TRIM_MIN_BEARISH = 2
BEARISH_COMPONENT = -0.2
# Sell-side ratings skew bullish; this consensus is "neutral" (≈ mostly Hold/Buy mix).
CONSENSUS_NEUTRAL = 0.30
UPSIDE_NEUTRAL_PCT = 8.0
STOP_ATR_MULTIPLE = 2.0
TREND_STRUCTURE = 0.5
MAX_REASONS = 3


def _clamp(value: float, low: float = -1.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


@dataclass
class Component:
    score: float
    # (signed weight of the reason, text); sign tells which side it supports.
    reasons: list[tuple[float, str]] = field(default_factory=list)


def score_analysts(view: AnalystView | None, price: float) -> Component | None:
    if view is None or (view.consensus is None and view.target_mean is None):
        return None
    reasons: list[tuple[float, str]] = []
    parts: list[tuple[float, float]] = []  # (weight, score)

    if view.consensus is not None:
        s = _clamp((view.consensus - CONSENSUS_NEUTRAL) / 0.5)
        parts.append((0.5, s))
        if s >= 0:
            text = f"{view.buys}/{view.total} analysts Buy"
        elif view.sells >= view.buys:
            text = f"{view.sells}/{view.total} analysts Sell"
        else:
            text = f"weak consensus ({view.buys}/{view.total} Buy)"
        reasons.append((s, text))
    if view.target_mean is not None and price > 0:
        upside = (view.target_mean / price - 1) * 100
        s = _clamp((upside - UPSIDE_NEUTRAL_PCT) / 20)
        parts.append((0.35, s))
        reasons.append((s, f"target {upside:+.0f}%"))
    net = view.upgrades_30d - view.downgrades_30d
    if view.upgrades_30d or view.downgrades_30d:
        s = _clamp(net / 3)
        parts.append((0.15, s))
        # Fresh rating changes are high-signal: rank them above timing indicators.
        cited = max(abs(s), 0.8) * (1 if s >= 0 else -1)
        if view.downgrades_30d > view.upgrades_30d:
            n = view.downgrades_30d
            reasons.append((cited, f"{n} downgrade{'s' if n > 1 else ''} in 30d"))
        elif view.upgrades_30d > view.downgrades_30d:
            n = view.upgrades_30d
            reasons.append((cited, f"{n} upgrade{'s' if n > 1 else ''} in 30d"))

    total_w = sum(w for w, _ in parts)
    return Component(sum(w * s for w, s in parts) / total_w, reasons)


def score_technical(t: TechnicalView) -> Component | None:
    parts: list[float] = []
    reasons: list[tuple[float, str]] = []
    if t.rsi is not None:
        if t.rsi < 30:
            s = 1.0
            reasons.append((s, f"RSI {t.rsi:.0f} oversold"))
        elif t.rsi > 70:
            s = -1.0
            reasons.append((s, f"RSI {t.rsi:.0f} overbought"))
        else:
            s = (50 - t.rsi) / 40
        parts.append(s)
    if t.macd_cross is not None or t.macd_above_signal is not None:
        if t.macd_cross == "bull":
            s = 1.0
            reasons.append((s, "MACD bullish cross"))
        elif t.macd_cross == "bear":
            s = -1.0
            reasons.append((s, "MACD bearish cross"))
        else:
            s = 0.3 if t.macd_above_signal else -0.3
        parts.append(s)
    if not parts:
        return None
    return Component(sum(parts) / len(parts), reasons)


def score_trend(t: TechnicalView) -> Component | None:
    if t.ema50 is None:
        return None
    reasons: list[tuple[float, str]] = []
    above50 = t.price > t.ema50
    golden = t.ema200 is not None and t.ema50 > t.ema200
    # A plain trend alone must not reach BUY; it needs a pullback or other support.
    if t.ema200 is None:
        structure = TREND_STRUCTURE if above50 else -TREND_STRUCTURE
    elif above50 and golden:
        structure = TREND_STRUCTURE
    elif not above50 and not golden:
        structure = -TREND_STRUCTURE
    else:
        structure = 0.1 if golden else -0.2
    s = structure
    if structure == TREND_STRUCTURE:
        reasons.append((0.4, "trend ↑"))
    elif structure == -TREND_STRUCTURE:
        reasons.append((-0.4, "trend ↓"))
    if not above50:
        reasons.append((-0.5, "< EMA50"))

    dd = t.pct_from_high
    rsi = t.rsi if t.rsi is not None else 50.0
    uptrend = golden or (t.ema200 is None and above50)
    # Pullback inside an uptrend: the classic add-on entry.
    if uptrend and dd is not None and -12.0 <= dd <= -3.0 and rsi < 50:
        s += 0.4
        reasons.append((0.8, f"pullback in uptrend ({dd:.0f}%)"))
    if dd is not None and dd < -25.0:
        s -= 0.3
        reasons.append((-0.6, f"{dd:.0f}% from high"))
    extended = rsi > 70 or (t.return_1m_pct is not None and t.return_1m_pct > 8.0)
    if extended and structure > 0:
        s -= 0.3
        if t.return_1m_pct is not None and t.return_1m_pct > 8.0:
            reasons.append((-0.5, f"+{t.return_1m_pct:.0f}% in 1m, extended"))
    return Component(_clamp(s), reasons)


def score_news(news: NewsView) -> Component | None:
    if news.sentiment is None or news.headlines == 0:
        return None
    s = _clamp(news.sentiment)
    reasons: list[tuple[float, str]] = []
    if s >= 0.3:
        reasons.append((s, "news positive"))
    elif s <= -0.3:
        reasons.append((s, "news negative"))
    return Component(s, reasons)


def _action(score: float, t: TechnicalView, components: dict[str, Component]) -> Action:
    if score >= BUY_AT:
        return "BUY"
    if score <= SELL_AT:
        return "SELL"
    overheated = (t.rsi or 0) > 75 and (t.return_1m_pct or 0) > 15
    bearish = sum(1 for c in components.values() if c.score < BEARISH_COMPONENT)
    if overheated or (score <= TRIM_AT and bearish >= TRIM_MIN_BEARISH):
        return "TRIM"
    return "HOLD"


def _confidence(action: Action, score: float, components: dict[str, Component], expected: int) -> Confidence:
    if action == "HOLD":
        return "Med" if abs(score) < 0.1 else "Low"
    sign = 1 if action == "BUY" else -1
    agree = sum(1 for c in components.values() if c.score * sign > 0.2)
    oppose = sum(1 for c in components.values() if c.score * sign < -0.2)
    coverage = len(components) / expected
    ratio = agree / len(components)
    if ratio >= 0.75 and oppose == 0 and abs(score) >= 0.5 and coverage >= 0.75:
        return "High"
    # Neutral components are not disagreement; Low means active conflict.
    if (agree and not oppose) or (ratio >= 0.5 and oppose <= 1):
        return "Med"
    return "Low"


def _pick_reasons(action: Action, components: dict[str, Component], weights: dict[str, float]) -> list[str]:
    sign = {"BUY": 1, "HOLD": 0, "TRIM": -1, "SELL": -1}[action]
    ranked: list[tuple[float, str]] = []
    for name, comp in components.items():
        for strength, text in comp.reasons:
            relevance = strength * sign if sign else abs(strength)
            if relevance > 0:
                ranked.append((relevance * weights[name], text))
    ranked.sort(key=lambda item: item[0], reverse=True)
    out: list[str] = []
    for _, text in ranked:
        if text not in out:
            out.append(text)
        if len(out) == MAX_REASONS:
            break
    return out


def decide(evidence: Evidence, *, demote_low_confidence: bool = True) -> ActionCall:
    """Score the evidence and return one explicit call.

    A BUY/TRIM/SELL whose components mostly disagree is not a clear call, so by
    default it is demoted to HOLD (mirrors the old SKIP_LOW_CONFIDENCE behavior).
    """
    t = evidence.technical
    weights = WEIGHTS[evidence.asset_class]
    scored = {
        "analysts": score_analysts(evidence.analysts, t.price) if "analysts" in weights else None,
        "technical": score_technical(t),
        "trend": score_trend(t),
        "news": score_news(evidence.news),
    }
    components = {name: comp for name, comp in scored.items() if comp is not None and name in weights}
    total_w = sum(weights[name] for name in components)
    score = sum(weights[n] * c.score for n, c in components.items()) / total_w if total_w else 0.0

    action = _action(score, t, components)
    confidence: Confidence = _confidence(action, score, components, len(weights)) if components else "Low"
    if demote_low_confidence and action != "HOLD" and confidence == "Low":
        action = "HOLD"
    analysts = evidence.analysts
    target = analysts.target_mean if analysts and evidence.asset_class == "stock" else None
    upside = (target / t.price - 1) * 100 if target and t.price else None
    stop = t.price - STOP_ATR_MULTIPLE * t.atr if action == "BUY" and t.atr else None

    return ActionCall(
        ticker=evidence.ticker,
        name=evidence.name,
        asset_class=evidence.asset_class,
        action=action,
        confidence=confidence,
        score=round(score, 3),
        price=t.price,
        currency=evidence.currency,
        target=target,
        upside_pct=round(upside, 1) if upside is not None else None,
        stop=round(stop, 2) if stop is not None and stop > 0 else None,
        analysts=analysts,
        reasons=_pick_reasons(action, components, weights),
        risk=evidence.news.risk,
    )
