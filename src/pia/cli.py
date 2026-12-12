"""``pia``: the single command-line entry point.

pia web                 dashboard + Advisor chat (+ Monitor scheduler, + Telegram bot)
pia bot                 Telegram bot on its own
pia monitor [options]   run the Monitor once
pia ask ["question"]    Advisor in the terminal (no question: interactive)
pia console             live terminal view of the last Monitor run
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import sys
from collections.abc import Sequence

RUN_TYPES = ("pre_market", "midday", "end_of_day", "manual")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pia",
        description="Personal Investment Assistant.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  pia web\n"
            '  pia ask "Should I buy ASML?"\n'
            "  pia monitor --quiet --print\n\n"
            "Run `pia <command> --help` for a command's options. With uv: `uv run pia …`."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    sub.add_parser(
        "web",
        help="dashboard and Advisor chat",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Web UI: Monitor dashboard and Advisor chat.",
        epilog=(
            "Serves on PIA_WEB_HOST:PIA_WEB_PORT (default 127.0.0.1:8765).\n"
            "PIA_MONITOR_SCHEDULER=true (default) runs the Monitor at 08:00/13:00/17:30.\n"
            "PIA_TELEGRAM_ENABLED=true (default) also runs the Telegram bot when\n"
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are set.\n"
            "PIA_WEB_TOKEN requires an X-PIA-Token header or ?token= on API calls."
        ),
    )
    sub.add_parser(
        "bot",
        help="Telegram bot on its own",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Telegram bot: /brief /ask /clear /status /stop.",
        epilog=(
            "Only needed without `pia web`, which runs the bot itself (PIA_TELEGRAM_ENABLED).\n"
            "Never run both against the same bot token: Telegram allows one poller.\n"
            "PIA_MONITOR_SCHEDULER=true (default) also runs the Monitor schedule here."
        ),
    )
    monitor = sub.add_parser(
        "monitor",
        help="run the Monitor once",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Run the Monitor once: assess the watchlist, persist state, notify.",
        epilog=(
            "manual and end_of_day send the full digest; pre_market and midday\n"
            "send only action changes.\n\n"
            "Example:\n"
            "  pia monitor --quiet --print   # refresh state, print the digest, send nothing"
        ),
    )
    monitor.add_argument("--run-type", choices=RUN_TYPES, default="manual")
    monitor.add_argument("--quiet", action="store_true", help="update state without sending notifications")
    monitor.add_argument("--print", dest="show", action="store_true", help="print the digest")

    ask = sub.add_parser(
        "ask",
        help="Advisor in the terminal",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Ask the Advisor. Without a question, starts an interactive session.",
        epilog=(
            "Interactive commands: /brief  /clear  /quit\n"
            "The conversation is kept in data/pia.db (thread `cli`).\n\n"
            "Examples:\n"
            '  pia ask "Should I buy ASML?"\n'
            "  pia ask --brief\n"
            "  pia ask"
        ),
    )
    ask.add_argument("question", nargs="?", help="one question; omit for interactive mode")
    ask.add_argument("--brief", action="store_true", help="print the action digest and exit")

    sub.add_parser("console", help="live terminal view of the last Monitor run")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    if args.command == "ask" and args.brief and args.question:
        build_parser().error("ask: give a question or --brief, not both")

    from pia.logging_config import configure_logging

    configure_logging()
    code = 0
    if args.command == "web":
        from pia.web.app import serve

        serve()
    elif args.command == "bot":
        from pia.bot.app import run_bot

        code = run_bot()
    elif args.command == "monitor":
        from pia.run_once import run_once

        code = asyncio.run(run_once(run_type=args.run_type, notify=not args.quiet, show=args.show))
    elif args.command == "ask":
        from pia.run_advisor import run

        run(args.question, brief=args.brief)
    elif args.command == "console":
        from pia.console import run as run_console

        with contextlib.suppress(KeyboardInterrupt):
            run_console()
    sys.exit(code)


if __name__ == "__main__":
    main()
