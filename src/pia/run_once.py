"""One-shot Monitor run (``pia monitor``, the scheduler and the dashboard Refresh button)."""

from __future__ import annotations

import logging

from pia.graphs.monitor import RUN_TYPES, run_monitor

logger = logging.getLogger(__name__)

VALID_RUN_TYPES = RUN_TYPES


async def run_once(*, run_type: str, notify: bool = True, show: bool = False) -> int:
    """Run the Monitor graph (which persists state) and return a process exit code."""
    try:
        result = await run_monitor(run_type=run_type, notify=notify)
    except Exception:
        logger.exception("Fatal error during Monitor run")
        return 1
    if show:
        if result.get("skipped"):
            print("Skipped: all watchlist exchanges are closed today (logs/scheduler.log).")
        else:
            print(result.get("digest") or "No calls.")
            print(f"\nNotified: {bool(result.get('notified'))}")
        for error in result.get("errors") or []:
            print(f"! {error}")
    if result.get("errors"):
        logger.warning("Run finished with %d non-fatal errors", len(result["errors"]))
    return 0
