from unittest import mock

from telegram.ext import Application

from pia.bot import app as bot_app
from pia.bot.telegram_handlers import ADVISOR_KEY
from pia.config import settings


async def test_embedded_bot_off_without_credentials():
    assert await bot_app.start_embedded(object()) is None


async def test_embedded_bot_off_when_disabled(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(settings, "PIA_TELEGRAM_ENABLED", False)
    assert await bot_app.start_embedded(object()) is None


def _configured(monkeypatch):
    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "42")


def test_embedded_application_has_no_own_lifecycle_hooks(monkeypatch):
    _configured(monkeypatch)
    embedded = bot_app.build_application(standalone=False)
    standalone = bot_app.build_application(standalone=True)
    assert embedded.post_init is None and embedded.post_shutdown is None
    assert standalone.post_init is not None and standalone.post_shutdown is not None
    commands = {c for h in embedded.handlers[0] for c in getattr(h, "commands", ())}
    assert {"start", "brief", "ask", "clear", "status", "stop"} <= commands


async def test_embedded_bot_shares_the_web_advisor_and_stops_cleanly(monkeypatch):
    _configured(monkeypatch)
    advisor = object()
    with (
        mock.patch.object(Application, "initialize", new=mock.AsyncMock()),
        mock.patch.object(Application, "start", new=mock.AsyncMock()),
        mock.patch.object(Application, "shutdown", new=mock.AsyncMock()) as shutdown,
        mock.patch("telegram.ext.Updater.start_polling", new=mock.AsyncMock()) as polling,
    ):
        application = await bot_app.start_embedded(advisor)
        assert application is not None
        assert application.bot_data[ADVISOR_KEY] is advisor
        polling.assert_awaited_once_with(drop_pending_updates=True, bootstrap_retries=-1)
        await bot_app.stop_embedded(application)
        shutdown.assert_awaited_once()


async def test_stop_inside_pia_web_stops_only_the_bot(monkeypatch):
    import asyncio

    from pia.bot import telegram_handlers as handlers

    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "42")
    application = mock.MagicMock()
    application.bot_data = {handlers.EMBEDDED_KEY: True}
    application.updater.running = True
    application.updater.stop = mock.AsyncMock()
    application.running = True
    application.stop = mock.AsyncMock()
    update = mock.MagicMock()
    update.effective_chat.id = 42
    update.message.reply_text = mock.AsyncMock()
    context = mock.MagicMock(application=application)

    await handlers.stop_command(update, context)
    await asyncio.sleep(0)  # let the background stop task run

    application.stop_running.assert_not_called()  # would stop pia web's event loop
    application.updater.stop.assert_awaited_once()
    application.stop.assert_awaited_once()
    assert "web dashboard keeps running" in update.message.reply_text.await_args.args[0]


async def test_stop_in_standalone_bot_ends_polling(monkeypatch):
    from pia.bot import telegram_handlers as handlers

    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "42")
    application = mock.MagicMock()
    application.bot_data = {}
    update = mock.MagicMock()
    update.effective_chat.id = 42
    update.message.reply_text = mock.AsyncMock()

    await handlers.stop_command(update, mock.MagicMock(application=application))
    application.stop_running.assert_called_once_with()
