"""Telegram bot command handlers for Advisor mode."""

from __future__ import annotations

import asyncio
import logging

from telegram import Update
from telegram.ext import ContextTypes

from pia.config import load_watchlist, settings
from pia.graphs.advisor import astream_answer, clear
from pia.state_persistence import NEXT_RUNS, load_state, stale_state_warning
from pia.tools.telegram_client import reply_telegram_text, telegram_configured

logger = logging.getLogger(__name__)

# bot_data key for the compiled Advisor graph (pia web's, or opened by pia bot's post_init).
ADVISOR_KEY = "advisor"
# bot_data flag: the bot runs inside pia web, so /stop must not end the shared event loop.
EMBEDDED_KEY = "embedded"
# Keeps the background stop task referenced until it finishes.
_STOP_TASK_KEY = "stop_task"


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
    application = context.application
    if application.bot_data.get(EMBEDDED_KEY):
        # Inside pia web: stop polling only. stop_running() would stop the web server's loop.
        # Application.stop() waits for running handlers, so it can't be awaited from this one.
        await update.message.reply_text(
            "Stopping the Telegram bot. The web dashboard keeps running; restart pia web to bring the bot back."
        )
        logger.info("Stop requested via Telegram (bot inside pia web)")
        application.bot_data[_STOP_TASK_KEY] = asyncio.create_task(_stop_embedded_bot(application))
        return
    await update.message.reply_text("Shutting down PIA Advisor…")
    logger.info("Stop requested via Telegram")
    application.stop_running()


async def _stop_embedded_bot(application) -> None:
    if application.updater is not None and application.updater.running:
        await application.updater.stop()
    if application.running:
        await application.stop()
    logger.info("Telegram bot stopped (pia web keeps running)")


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _authorized(update):
        return
    if update.message is None:
        return
    if not telegram_configured():
        await update.message.reply_text("Telegram is not fully configured in .env")
        return
    await update.message.reply_text("PIA Advisor ready. /brief /ask /clear /status /stop")
