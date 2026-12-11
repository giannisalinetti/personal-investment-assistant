"""Single renderer for ActionCalls: Monitor digest, Advisor verdict card, dashboard rows."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from pia.models import Action, ActionCall

DISCLAIMER = "Not financial advice."

CURRENCY_SYMBOLS = {"EUR": "€", "USD": "$", "GBP": "£", "GBp": "p", "JPY": "¥", "CHF": "CHF "}
EMOJI: dict[Action, str] = {"BUY": "🟢", "HOLD": "⚪", "TRIM": "🟠", "SELL": "🔴"}
GROUPS: tuple[tuple[Action, str], ...] = (
    ("BUY", "BUY"),
    ("TRIM", "TRIM (if held)"),
    ("SELL", "SELL (if held)"),
)
_CONF_ORDER = {"High": 0, "Med": 1, "Low": 2}
MIN_TICKER_WIDTH = 6


def money(value: float, currency: str) -> str:
    symbol = CURRENCY_SYMBOLS.get(currency)
    amount = f"{value:,.0f}" if abs(value) >= 100 else f"{value:,.2f}"
    if symbol is None:
        return f"{amount} {currency}"
    if symbol == "p":
        return f"{amount}p"
    return f"{symbol}{amount}"


def price_line(call: ActionCall) -> str:
    """'€682 → €810 (+19%)' or just '€131' when there is no target."""
    text = money(call.price, call.currency)
    if call.target is not None and call.upside_pct is not None:
        text += f" → {money(call.target, call.currency)} ({call.upside_pct:+.0f}%)"
    return text


def _sort_key(call: ActionCall) -> tuple[int, float]:
    return (_CONF_ORDER[call.confidence], -abs(call.score))


def digest(
    calls: Iterable[ActionCall],
    *,
    when: datetime,
    previous: Mapping[str, Action] | None = None,
    unavailable: Iterable[str] = (),
) -> str:
    """Monitor action digest: BUY / TRIM / SELL groups, HOLDs on one line.

    ``previous`` maps ticker -> last action; changed tickers get '(was X)'.
    ``unavailable`` lists watchlist tickers that could not be assessed (no market data).
    """
    calls = list(calls)
    previous = previous or {}
    actionable = [c for c in calls if c.action != "HOLD"]
    count = len(actionable)
    noun = "action" if count == 1 else "actions"
    lines = [f"PIA · {when:%a %d %b · %H:%M} · {count or 'no'} {noun}"]
    width = max([MIN_TICKER_WIDTH, *(len(c.ticker) for c in actionable)])
    indent = " " * (width + 1)

    for action, label in GROUPS:
        group = sorted((c for c in actionable if c.action == action), key=_sort_key)
        if not group:
            continue
        lines += ["", f"{EMOJI[action]} {label}"]
        for call in group:
            head = f"{call.ticker:<{width}} {price_line(call)}  conf {call.confidence}"
            was = previous.get(call.ticker)
            if was and was != call.action:
                head += f"  (was {was})"
            lines.append(head)
            if call.reasons:
                lines.append(indent + " · ".join(call.reasons))

    holds = [
        f"{c.ticker} (was {previous[c.ticker]})" if previous.get(c.ticker, "HOLD") != "HOLD" else c.ticker
        for c in calls
        if c.action == "HOLD"
    ]
    if holds:
        lines += ["", f"{EMOJI['HOLD']} HOLD  " + " ".join(holds)]
    if missing := list(unavailable):
        lines += ["", "⚠️ No data  " + " ".join(missing)]
    lines += ["", DISCLAIMER]
    return "\n".join(lines)


def card(call: ActionCall, *, why: list[str] | None = None, risk: str | None = None) -> str:
    """Advisor verdict card. ``why``/``risk`` may be LLM-worded; levels come from ``call``."""
    lines = [f"{call.ticker} — {call.action}  (confidence: {call.confidence})"]
    levels = [f"Price {money(call.price, call.currency)}"]
    if call.target is not None and call.upside_pct is not None:
        levels.append(f"Target {money(call.target, call.currency)} ({call.upside_pct:+.0f}%)")
    if call.stop is not None:
        levels.append(f"Stop {money(call.stop, call.currency)}")
    lines.append(" · ".join(levels))
    a = call.analysts
    if a is not None and a.total:
        lines.append(f"Analysts {a.buys} Buy / {a.hold} Hold / {a.sells} Sell")
    bullets = (why or call.reasons)[:3]
    if bullets:
        lines += ["", "Why"] + [f"• {item}" for item in bullets]
    risk_line = risk if risk is not None else call.risk
    if risk_line:
        lines += ["", f"Risk: {risk_line}"]
    if call.action in {"TRIM", "SELL"}:
        lines.append("(Applies if you hold it.)")
    lines += ["", DISCLAIMER]
    return "\n".join(lines)


def telegram(text: str) -> str:
    """Fenced block: the Telegram client renders it as <pre>, keeping digest columns aligned."""
    return f"```\n{text}\n```"


def dashboard_row(call: ActionCall) -> dict:
    """Flat row for the web dashboard (action pill + one-line summary)."""
    return {
        "ticker": call.ticker,
        "name": call.name,
        "asset_class": call.asset_class,
        "action": call.action,
        "emoji": EMOJI[call.action],
        "confidence": call.confidence,
        "price": price_line(call),
        "stop": money(call.stop, call.currency) if call.stop is not None else None,
        "reasons": " · ".join(call.reasons),
        "risk": call.risk,
    }
