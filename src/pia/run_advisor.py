"""``pia ask``: Advisor in the terminal: REPL, one question, or the brief (thread ``cli``)."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from rich.console import Console
from rich.live import Live
from rich.text import Text

from pia.graphs.advisor import astream_answer, clear, open_advisor

logger = logging.getLogger(__name__)
console = Console()

CLI_THREAD_ID = "cli"
_REPL_QUIT = frozenset({"/quit", "/exit", "/q"})
_REPL_CLEAR = "/clear"
_REPL_BRIEF = "/brief"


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


async def _run(question: str | None, brief: bool) -> None:
    async with open_advisor() as graph:
        if brief:
            await _answer(graph, mode="brief", question="")
        elif question:
            await _answer(graph, mode="ask", question=question.strip())
        else:
            await _repl(graph)


def run(question: str | None = None, *, brief: bool = False) -> None:
    """``pia ask``: one question, the brief, or (no question) the interactive REPL."""
    try:
        asyncio.run(_run(question, brief))
    except KeyboardInterrupt:
        console.print()
