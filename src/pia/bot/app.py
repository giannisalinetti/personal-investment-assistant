"""Telegram Advisor bot: /brief, /ask, /clear, /status, /stop.

Runs inside ``pia web`` (``PIA_TELEGRAM_ENABLED``, sharing the web's Advisor graph and
Monitor scheduler) or on its own with ``pia bot``.
"""

from __future__ import annotations

import logging
from contextlib import AsyncExitStack
from typing import Any

from telegram.ext import Application, CommandHandler, ContextTypes

from pia.bot.telegram_handlers import (
    ADVISOR_KEY,
    EMBEDDED_KEY,
    ask_command,
    brief_command,
    clear_command,
    start_command,
    status_command,
    stop_command,
)
from pia.config import settings
from pia.graphs.advisor import open_advisor
from pia.monitor_scheduler import start_monitor_scheduler, stop_monitor_scheduler
from pia.tools.telegram_client import telegram_configured

logger = logging.getLogger(__name__)

_EXIT_STACK_KEY = "exit_stack"


def build_application(*, standalone: bool) -> Application:
    """Telegram application with the Advisor command handlers.

    ``standalone`` opens its own Advisor graph and Monitor scheduler (``pia bot``);
    embedded, the caller sets ``bot_data[ADVISOR_KEY]`` and owns the scheduler.
    """
    if not telegram_configured():
        raise RuntimeError("Telegram is not configured. Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env")

    builder = (
        Application.builder()
        .token(settings.TELEGRAM_BOT_TOKEN)
        .connect_timeout(30.0)
        .read_timeout(30.0)
        .write_timeout(30.0)
        .get_updates_connect_timeout(60.0)
        .get_updates_read_timeout(90.0)
        .get_updates_write_timeout(30.0)
        .get_updates_pool_timeout(30.0)
    )
    if standalone:
        builder = builder.post_init(_post_init).post_shutdown(_post_shutdown)
    application = builder.build()
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("brief", brief_command))
    application.add_handler(CommandHandler("ask", ask_command))
    application.add_handler(CommandHandler("clear", clear_command))
    application.add_handler(CommandHandler("status", status_command))
    application.add_handler(CommandHandler("stop", stop_command))
    application.add_error_handler(_log_telegram_error)
    return application


async def _post_init(application: Application) -> None:
    stack = AsyncExitStack()
    application.bot_data[ADVISOR_KEY] = await stack.enter_async_context(open_advisor())
    application.bot_data[_EXIT_STACK_KEY] = stack
    start_monitor_scheduler()
    logger.info("pia bot ready (Monitor scheduler %s)", "on" if settings.PIA_MONITOR_SCHEDULER else "off")


async def _post_shutdown(application: Application) -> None:
    stop_monitor_scheduler()
    if stack := application.bot_data.pop(_EXIT_STACK_KEY, None):
        await stack.aclose()


async def _log_telegram_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log handler failures (common after sleep when the network stack recovers slowly)."""
    if context.error is not None:
        logger.exception("Telegram handler error (update=%s): %s", update, context.error)


async def start_embedded(advisor: Any) -> Application | None:
    """Start polling inside a running event loop (the web lifespan). None when disabled."""
    if not settings.PIA_TELEGRAM_ENABLED:
        return None
    if not telegram_configured():
        logger.info("Telegram bot off: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")
        return None
    application = build_application(standalone=False)
    application.bot_data[ADVISOR_KEY] = advisor
    application.bot_data[EMBEDDED_KEY] = True
    await application.initialize()
    assert application.updater is not None
    # drop_pending_updates avoids a burst of stale commands after wake from sleep
    await application.updater.start_polling(drop_pending_updates=True, bootstrap_retries=-1)
    await application.start()
    logger.info("Telegram bot started (inside pia web)")
    return application


async def stop_embedded(application: Application | None) -> None:
    if application is None:
        return
    if application.updater is not None and application.updater.running:
        await application.updater.stop()
    if application.running:
        await application.stop()
    await application.shutdown()
    logger.info("Telegram bot stopped")


def run_bot() -> int:
    """``pia bot``: Telegram polling in its own process. Returns an exit code."""
    logger.info("Starting PIA Telegram bot (polling)")
    try:
        application = build_application(standalone=True)
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1
    application.run_polling(drop_pending_updates=True, bootstrap_retries=-1, close_loop=False)
    logger.info("Telegram bot stopped")
    return 0
