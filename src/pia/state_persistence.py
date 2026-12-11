"""Atomic persistence of Monitor output to data/state.json (+ staleness helpers)."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pia.config import PROJECT_ROOT, load_watchlist, settings, watchlist_counts
from pia.models import ActionCall

logger = logging.getLogger(__name__)

DATA_DIR = PROJECT_ROOT / "data"
STATE_PATH = DATA_DIR / "state.json"
STATE_TMP_PATH = DATA_DIR / "state.json.tmp"

NEXT_RUNS = {
    "pre_market": "08:00",
    "midday": "13:00",
    "end_of_day": "17:30",
}

_CONFIDENCE_LEGACY = {"High": "HIGH", "Med": "MEDIUM", "Low": "LOW"}
# On a skipped (markets closed) run, keep the last real analysis on screen.
_PRESERVE_ON_SKIP = ("calls", "details", "digest", "signals", "changed")


def monitor_model_label() -> str:
    provider = settings.resolved_monitor_provider()
    model = {
        "anthropic": settings.ANTHROPIC_MODEL,
        "openai": settings.OPENAI_MODEL,
        "openai-compatible": settings.OPENAI_MODEL,
        "vllm": settings.OPENAI_MODEL,
    }.get(provider, settings.OLLAMA_MODEL)
    return f"{provider}:{model}"


def _legacy_signals(calls: list[ActionCall]) -> list[dict]:
    """Pre-v2 'signals' shape still read by the Advisor until it moves to the graph (Phase 4)."""
    out = []
    for call in calls:
        rationale = " · ".join(call.reasons) or "No strong signals"
        if call.risk:
            rationale += f"; risk: {call.risk}"
        out.append(
            {
                "ticker": call.ticker,
                "asset_class": call.asset_class,
                "signal": call.action,
                "confidence": _CONFIDENCE_LEGACY[call.confidence],
                "strength": call.score,
                "rationale": rationale,
            }
        )
    return out


def _details(state: Mapping[str, Any]) -> dict[str, dict]:
    headlines = state.get("headlines") or {}
    details: dict[str, dict] = {}
    for evidence in state.get("evidence") or []:
        details[evidence.ticker] = {
            "technical": evidence.technical.model_dump(),
            "headlines": [
                {k: article.get(k) for k in ("title", "source", "link", "published")}
                for article in headlines.get(evidence.ticker, [])
            ],
        }
    return details


def monitor_document(state: Mapping[str, Any]) -> dict:
    """state.json v2: ActionCalls + per-ticker details + digest (+ legacy signals)."""
    entries = state.get("entries") or load_watchlist()
    calls: list[ActionCall] = state.get("calls") or []
    return {
        "version": 2,
        "last_run": datetime.now(UTC).isoformat(),
        "run_type": state.get("run_type", "manual"),
        "skipped": bool(state.get("skipped")),
        "next_runs": NEXT_RUNS,
        "model": monitor_model_label(),
        "watchlist_count": len(entries),
        "watchlist_counts": watchlist_counts(entries),
        "calls": [call.model_dump() for call in calls],
        "details": _details(state),
        "digest": state.get("digest"),
        "notified": bool(state.get("notified")),
        "changed": dict(state.get("changed") or {}),
        "errors": list(state.get("errors") or []),
        "signals": _legacy_signals(calls),
        "suggestions": [],
        "watchlist_note": None,
    }


def write_state(document: dict) -> Path:
    """Write atomically so readers never see a partial file."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    STATE_TMP_PATH.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(STATE_TMP_PATH, STATE_PATH)
    logger.info("Persisted state to %s", STATE_PATH)
    return STATE_PATH


def persist_monitor(state: Mapping[str, Any]) -> Path:
    document = monitor_document(state)
    if document["skipped"]:
        previous = load_state()
        if previous and not previous.get("skipped"):
            for key in _PRESERVE_ON_SKIP:
                if key in previous:
                    document[key] = previous[key]
            logger.info("Skipped run: kept the previous analysis in state.json")
    return write_state(document)


def load_calls(document: dict | None) -> list[ActionCall]:
    """ActionCalls from a v2 document ([] for missing / pre-v2 state)."""
    if not document:
        return []
    return [ActionCall.model_validate(raw) for raw in document.get("calls") or []]


def load_state() -> dict | None:
    """Load persisted Monitor state, or None if missing or invalid."""
    if not STATE_PATH.exists():
        return None
    try:
        document = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("Failed to read state.json: %s", exc)
        return None
    return document if isinstance(document, dict) else None


def state_age_hours(document: dict) -> float | None:
    """Return hours since last_run, or None if timestamp is missing or invalid."""
    last_run = document.get("last_run")
    if not last_run:
        return None
    try:
        parsed = datetime.fromisoformat(str(last_run).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    delta = datetime.now(UTC) - parsed.astimezone(UTC)
    return delta.total_seconds() / 3600.0


def is_state_stale(document: dict | None) -> bool:
    """Return True when state is missing or older than ADVISOR_STALE_STATE_HOURS."""
    if document is None:
        return True
    age = state_age_hours(document)
    if age is None:
        return True
    return age > settings.ADVISOR_STALE_STATE_HOURS


def stale_state_warning(document: dict | None) -> str | None:
    """Return a user-facing warning when Monitor state is missing or stale."""
    if document is None:
        return (
            "No Monitor run data found. Click Refresh Monitor on the dashboard, "
            "or wait for the next scheduled run (08:00 / 13:00 / 17:30)."
        )
    age = state_age_hours(document)
    if age is None:
        return "Monitor state timestamp is invalid — results may be unreliable."
    if age > settings.ADVISOR_STALE_STATE_HOURS:
        return (
            f"Monitor data is {age:.1f}h old (stale after "
            f"{settings.ADVISOR_STALE_STATE_HOURS:g}h). Click Refresh Monitor "
            "on the dashboard, or wait for the next scheduled run "
            f"({', '.join(f'{k} {v}' for k, v in NEXT_RUNS.items())} {settings.TIMEZONE})."
        )
    return None
