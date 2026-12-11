"""Telegram bot command handlers for Advisor mode."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from pia.config import load_watchlist, settings
from pia.graphs.advisor import astream_answer, clear
from pia.render import DISCLAIMER
from pia.state_persistence import NEXT_RUNS, load_state, stale_state_warning
from pia.tools.telegram_client import reply_telegram_text, telegram_configured

logger = logging.getLogger(__name__)

_DISCLAIMER_SHOWN_KEY = "disclaimer_shown"
# bot_data key for the compiled Advisor graph (opened in main._post_init).
ADVISOR_KEY = "advisor"


def _authorized(update: Update) -> bool:
    if update.effective_chat is None:
        return False
    expected = settings.TELEGRAM_CHAT_ID.strip()
    if not expected:
        return False
    return str(update.effective_chat.id) == expected


def _thread_id(update: Update) -> str:
    return f"telegram:{update.effective_chat.id if update.effective_chat else 'unknown'}"


async def _reply_advisor(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    question: str,
    mode: str,
) -> None:
    """First status as a message, then the final answer (no token streaming on Telegram)."""
    if update.message is None:
        return
    graph = context.application.bot_data[ADVISOR_KEY]
    answer = ""
    status_sent = False
    try:
        async for kind, text in astream_answer(
            graph, thread_id=_thread_id(update), mode=mode, question=question
        ):
            if kind == "status" and not status_sent:
                await update.message.reply_text(text)
                status_sent = True
            elif kind == "done":
                answer = text
    except Exception as exc:
        logger.exception("Telegram advisor failed: %s", exc)
        answer = f"Advisor request failed ({exc})."
    await reply_telegram_text(update.message, answer or "No answer.")


async def brief_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    await _reply_advisor(update, context, question="", mode="brief")


async def ask_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    question = " ".join(context.args or []).strip()
    if not question:
        if update.message is not None:
            await update.message.reply_text("Usage: /ask <your question>")
        return
    await _reply_advisor(update, context, question=question, mode="ask")


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    if update.message is None:
        return

    state = load_state()
    if state is None:
        last_run_line = "no run yet"
        signals_line = "actions —"
    else:
        last_run_line = f"{state.get('last_run', 'unknown')} ({state.get('run_type', 'manual')})"
        calls = state.get("calls") or []
        signals_line = f"actions {sum(1 for c in calls if c.get('action') != 'HOLD')}/{len(calls)}"
        warning = stale_state_warning(state)
        if warning:
            last_run_line = f"{last_run_line}; {warning}"

    next_runs = ", ".join(f"{name} {time}" for name, time in NEXT_RUNS.items())
    msg = (
        f"PIA Advisor — {settings.TIMEZONE}\n"
        f"Next: {next_runs}\n"
        f"Model: {state.get('model') if state else settings.OLLAMA_MODEL} | Watchlist: {len(load_watchlist())}\n"
        f"Last: {last_run_line} | {signals_line}"
    )
    await update.message.reply_text(msg)


async def clear_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    if update.message is None:
        return
    await clear(context.application.bot_data[ADVISOR_KEY], _thread_id(update))
    await update.message.reply_text("Conversation history cleared.")


async def stop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    if update.message is None:
        return
    await update.message.reply_text("Shutting down PIA Advisor…")
    logger.info("Stop requested via Telegram")
    context.application.stop_running()


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    if update.message is None:
        return
    if not telegram_configured():
        await update.message.reply_text("Telegram is not fully configured in .env")
        return
    await update.message.reply_text(f"{DISCLAIMER}\nPIA Advisor ready. /brief /ask /clear /status /stop")
    context.application.bot_data[_DISCLAIMER_SHOWN_KEY] = True
