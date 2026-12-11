"""Telegram bot command handlers for Advisor mode."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from pia.advisor_history import append_exchange, clear_history, load_turns
from pia.advisor_scan import scan_status_message
from pia.config import load_watchlist, settings
from pia.nodes.advisor import advisor_respond, resolve_advisor_targets
from pia.render import DISCLAIMER
from pia.state_persistence import NEXT_RUNS, load_state, stale_state_warning
from pia.tools.telegram_client import reply_telegram_text, telegram_configured

logger = logging.getLogger(__name__)

_DISCLAIMER_SHOWN_KEY = "disclaimer_shown"


def _authorized(update: Update) -> bool:
    if update.effective_chat is None:
        return False
    expected = settings.TELEGRAM_CHAT_ID.strip()
    if not expected:
        return False
    return str(update.effective_chat.id) == expected


def _history(context: ContextTypes.DEFAULT_TYPE) -> list[dict]:
    return load_turns()


def _chat_id(update: Update) -> str | None:
    if update.effective_chat is None:
        return None
    return str(update.effective_chat.id)


async def _reply_advisor(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    question: str,
    mode: str,
) -> None:
    if update.message is None:
        return
    watchlist = load_watchlist()
    targets, on_demand, scan = await resolve_advisor_targets(
        question=question,
        watchlist=watchlist,
        mode=mode,
    )
    if scan_message := scan_status_message(scan):
        status = f"📊 {scan_message.capitalize()}…"
    elif on_demand and on_demand.get("tickers"):
        tickers = ", ".join(on_demand["tickers"])
        status = f"📊 On-demand analysis for {tickers}…"
    elif targets:
        status = f"🧠 Fetching headlines for {', '.join(e.ticker for e in targets)}…"
    else:
        status = "🧠 Thinking… this may take a few minutes."
    await update.message.reply_text(status)
    state = load_state()
    history = _history(context)
    answer = await advisor_respond(
        question=question,
        state=state,
        watchlist=watchlist,
        history=history,
        mode=mode,
        resolved=(targets, on_demand, scan),
    )
    user_label = question if mode == "ask" and question else "/brief"
    append_exchange(
        user=user_label,
        assistant=answer,
        telegram_chat_id=_chat_id(update),
    )
    await reply_telegram_text(update.message, answer)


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
    clear_history(telegram_chat_id=_chat_id(update))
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
