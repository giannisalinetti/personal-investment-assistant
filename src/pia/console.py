"""Rich terminal dashboard — read-only view of data/state.json."""

from __future__ import annotations

import sys
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.text import Text

from pia.cli import command_parser
from pia.config import settings
from pia.state_persistence import load_state, stale_state_warning, state_age_hours

REFRESH_SECONDS = 10


def _render_dashboard(document: dict | None) -> Panel:
    if document is None:
        body = Text(
            "No state.json found. Run `uv run pia-graph` or wait for a scheduled pia-run.", style="yellow"
        )
        return Panel(body, title="Personal Investment Assistant", border_style="red")

    lines: list[Text] = []
    age = state_age_hours(document)
    if age is None or age > settings.ADVISOR_STALE_STATE_HOURS:
        lines.append(Text(stale_state_warning(document) or "State timestamp invalid", style="bold yellow"))
    run = f"{document.get('last_run', 'unknown')} · {document.get('run_type', 'manual')}"
    if document.get("skipped"):
        run += " (skipped: markets closed, showing previous analysis)"
    lines.append(
        Text.assemble(("Last run: ", "bold"), run, ("  Model: ", "bold"), document.get("model", "?"))
    )
    lines.append(Text(""))
    lines.append(Text(document.get("digest") or "No calls yet (pre-v2 state: run the Monitor once)."))
    errors = document.get("errors") or []
    if errors:
        lines += [Text(""), Text("Errors: " + "; ".join(errors), style="yellow")]
    now = datetime.now(ZoneInfo(settings.TIMEZONE)).strftime("%H:%M %Z")
    lines += [Text(""), Text(f"Updated {now}  │  Refresh: {REFRESH_SECONDS}s  │  [q] quit", style="dim")]
    return Panel(Group(*lines), title="Personal Investment Assistant", border_style="blue")


def _wait_for_quit(stop_event: threading.Event) -> None:
    while not stop_event.is_set():
        try:
            line = input()
        except EOFError:
            stop_event.set()
            return
        if line.strip().lower() == "q":
            stop_event.set()


def _parse_args() -> None:
    parser = command_parser(
        "pia-console",
        "Rich terminal dashboard — read-only view of data/state.json.",
        epilog=(
            "Refreshes every 10 seconds. Type q + Enter to quit.\n"
            "Monitor scheduled runs continue independently.\n\n"
            "Example:\n"
            "  uv run pia-console"
        ),
    )
    parser.parse_args()


def main() -> None:
    _parse_args()
    console = Console()
    stop_event = threading.Event()
    threading.Thread(target=_wait_for_quit, args=(stop_event,), daemon=True).start()

    console.print("[dim]Type q + Enter to quit. Monitor service keeps running independently.[/dim]\n")
    with Live(console=console, refresh_per_second=4, screen=True) as live:
        while not stop_event.is_set():
            live.update(_render_dashboard(load_state()))
            for _ in range(REFRESH_SECONDS * 4):
                if stop_event.is_set():
                    break
                time.sleep(0.25)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
