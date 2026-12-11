"""One-shot Monitor entry points: ``pia-run`` (scheduled/manual) and ``pia-graph`` (dev)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from pia.cli import command_parser
from pia.graphs.monitor import RUN_TYPES, run_monitor
from pia.logging_config import configure_logging

configure_logging()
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


def _parse_args(prog: str, description: str, *, default_run_type: str) -> argparse.Namespace:
    parser = command_parser(
        prog,
        description,
        epilog=(
            "Manual runs always notify with the full digest; scheduled pre_market/midday\n"
            "runs notify only on action changes; end_of_day always sends the digest.\n\n"
            "Examples:\n"
            "  uv run pia-run --run-type pre_market\n"
            "  uv run pia-run --quiet --print      # refresh state, print digest, send nothing"
        ),
    )
    parser.add_argument("--run-type", choices=RUN_TYPES, default=default_run_type)
    parser.add_argument("--quiet", action="store_true", help="Update state without sending notifications")
    parser.add_argument("--print", dest="show", action="store_true", help="Print the digest to stdout")
    return parser.parse_args()


def main() -> None:
    args = _parse_args(
        "pia-run", "Run the Monitor once, persist state, notify, and exit.", default_run_type="manual"
    )
    sys.exit(asyncio.run(run_once(run_type=args.run_type, notify=not args.quiet, show=args.show)))


def graph_main() -> None:
    """``pia-graph``: manual Monitor run that also prints the digest."""
    args = _parse_args("pia-graph", "Run the Monitor graph and print the digest.", default_run_type="manual")
    sys.exit(asyncio.run(run_once(run_type=args.run_type, notify=not args.quiet, show=True)))


if __name__ == "__main__":
    main()
