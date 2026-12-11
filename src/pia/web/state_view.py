"""Serialize Monitor state (v2 ActionCalls) for the dashboard API and HTML views."""

from __future__ import annotations

from pia.config import ASSET_CLASS_LABELS, AssetClass, settings, watchlist_counts
from pia.models import ActionCall
from pia.render import dashboard_row
from pia.state_persistence import NEXT_RUNS, load_calls, load_state, stale_state_warning, state_age_hours

_CLASS_ORDER: tuple[AssetClass, ...] = ("stock", "etf", "etc")
_ACTION_ORDER = {"BUY": 0, "SELL": 1, "TRIM": 2, "HOLD": 3}


def _row(call: ActionCall, details: dict, changed: dict) -> dict:
    detail = details.get(call.ticker) or {}
    analysts = call.analysts
    return dashboard_row(call) | {
        "was": changed.get(call.ticker),
        "detail": {
            "technical": detail.get("technical") or {},
            "headlines": detail.get("headlines") or [],
            "analysts": (
                {"buy": analysts.buys, "hold": analysts.hold, "sell": analysts.sells, "total": analysts.total}
                if analysts and analysts.total
                else None
            ),
        },
    }


def build_dashboard_view(document: dict | None) -> dict:
    """JSON-serializable dashboard payload: per-class sections of action rows."""
    base = {"next_runs": NEXT_RUNS, "timezone": settings.TIMEZONE, "sections": []}
    if document is None or document.get("version") != 2:
        return base | {
            "available": False,
            "message": "No Monitor results yet. Click Refresh Monitor or wait for the next scheduled run.",
            "watchlist_counts": watchlist_counts(),
        }

    counts = document.get("watchlist_counts") or watchlist_counts()
    details = document.get("details") or {}
    changed = document.get("changed") or {}
    calls = sorted(load_calls(document), key=lambda c: (_ACTION_ORDER[c.action], -abs(c.score)))
    sections = [
        {
            "asset_class": asset_class,
            "label": ASSET_CLASS_LABELS[asset_class],
            "watchlist_count": counts.get(asset_class, 0),
            "rows": [_row(c, details, changed) for c in calls if c.asset_class == asset_class],
        }
        for asset_class in _CLASS_ORDER
    ]
    age = state_age_hours(document)
    run = f"{document.get('last_run', 'unknown')} · {document.get('run_type', 'manual')}"
    return base | {
        "available": True,
        "model": document.get("model"),
        "watchlist_count": document.get("watchlist_count"),
        "watchlist_counts": counts,
        "last_run": run + (" (skipped: markets closed)" if document.get("skipped") else ""),
        "stale_warning": stale_state_warning(document),
        "state_age_hours": round(age, 2) if age is not None else None,
        "actions": sum(1 for c in calls if c.action != "HOLD"),
        "notified": bool(document.get("notified")),
        "sections": sections,
        "errors": document.get("errors", []),
        "next_runs": document.get("next_runs", NEXT_RUNS),
    }


def get_dashboard_view() -> dict:
    return build_dashboard_view(load_state())
