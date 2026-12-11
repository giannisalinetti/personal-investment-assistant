"""Advisor CLI: interactive REPL, or one question with --ask / --brief."""

from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any

from rich.console import Console
from rich.live import Live
from rich.text import Text

from pia.cli import command_parser
from pia.graphs.advisor import astream_answer, clear, open_advisor
from pia.logging_config import configure_logging
from pia.render import DISCLAIMER

configure_logging()
logger = logging.getLogger(__name__)
console = Console()

CLI_THREAD_ID = "cli"
_REPL_QUIT = frozenset({"/quit", "/exit", "/q"})
_REPL_CLEAR = "/clear"
_REPL_BRIEF = "/brief"


def _parse_args():
    parser = command_parser(
        "pia-advisor",
        "Advisor: ask about your watchlist from the terminal (conversation kept in data/pia.db).",
        epilog=(
            "REPL commands:\n"
            "  /brief   Action digest from the latest Monitor run\n"
            "  /clear   Reset the conversation\n"
            "  /quit    Exit (also: /exit, /q)\n\n"
            "Or type any free-form investment question.\n\n"
            "Examples:\n"
            "  uv run pia-advisor\n"
            '  uv run pia-advisor --ask "Should I buy ASML?"\n'
            "  uv run pia-advisor --brief"
        ),
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--ask", metavar="QUESTION", help="answer one question and exit")
    group.add_argument("--brief", action="store_true", help="print the brief and exit")
    return parser.parse_args()


async def _answer(graph: Any, *, mode: str, question: str) -> str:
    """Stream status and agent tokens into a live view, then show the final answer."""
    answer = ""
    draft = ""
    with Live(Text("…", style="dim"), console=console, refresh_per_second=12, transient=True) as live:
        async for kind, text in astream_answer(graph, thread_id=CLI_THREAD_ID, mode=mode, question=question):
            if kind == "status":
                draft = ""
                live.update(Text(text, style="dim"))
            elif kind == "token":
                draft += text
                live.update(Text(draft))
            elif kind == "done":
                answer = text
    console.print(answer)
    console.print()
    return answer


async def _repl(graph: Any) -> None:
    console.print("[bold]Personal Investment Assistant — Advisor[/bold]")
    console.print(DISCLAIMER)
    console.print()
    console.print(
        "Commands: [cyan]/brief[/cyan]  [cyan]/clear[/cyan]  [cyan]/quit[/cyan]  or type a question\n"
    )

    while True:
        try:
            user_input = console.input("[bold green]ask>[/bold green] ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            break
        if not user_input:
            continue
        normalized = user_input.lower()
        if normalized in _REPL_QUIT:
            break
        if normalized == _REPL_CLEAR:
            await clear(graph, CLI_THREAD_ID)
            console.print("[dim]Conversation cleared.[/dim]\n")
            continue
        if normalized == _REPL_BRIEF:
            await _answer(graph, mode="brief", question="")
        else:
            await _answer(graph, mode="ask", question=user_input)


async def _run(args) -> None:
    async with open_advisor() as graph:
        if args.brief:
            await _answer(graph, mode="brief", question="")
        elif args.ask:
            await _answer(graph, mode="ask", question=args.ask.strip())
        else:
            await _repl(graph)


def main() -> None:
    args = _parse_args()
    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        console.print()
    sys.exit(0)


if __name__ == "__main__":
    main()
