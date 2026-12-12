"""Telegram client: send and reply, with markdown-ish text converted to Telegram HTML."""

from __future__ import annotations

import html
import logging
import re

import httpx
from telegram import Message
from telegram.error import BadRequest

from pia.config import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- formatting
_CODE_FENCE = re.compile(r"```([\s\S]*?)```")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC_STAR = re.compile(r"(?<!\*)\*(?!\*)([^*\n]+?)(?<!\*)\*(?!\*)")
_HEADING = re.compile(r"^(#{1,6})\s+(.+)$")
_BARE_URL = re.compile(r"(?<![\w\"'=])(https?://[^\s<>\[\]]+)")


def _escape(text: str) -> str:
    return html.escape(text, quote=False)


def to_telegram_html(text: str) -> str:
    """Convert markdown-ish plain text to Telegram HTML (parse_mode=HTML).

    Escapes raw HTML, then applies a conservative markdown subset:
    headings, bold, italic (*…*), inline/fenced code, markdown links, bare URLs.
    """
    body = text.strip()
    if not body:
        return ""

    placeholders: dict[str, str] = {}
    counter = 0

    def _ph(snippet: str) -> str:
        nonlocal counter
        key = f"\x00PH{counter}\x00"
        counter += 1
        placeholders[key] = snippet
        return key

    def _fence(match: re.Match[str]) -> str:
        return _ph(f"<pre>{_escape(match.group(1).strip(chr(10)))}</pre>")

    body = _CODE_FENCE.sub(_fence, body)

    def _code(match: re.Match[str]) -> str:
        return _ph(f"<code>{_escape(match.group(1))}</code>")

    body = _INLINE_CODE.sub(_code, body)

    def _md_link(match: re.Match[str]) -> str:
        label = _escape(match.group(1))
        href = html.escape(match.group(2), quote=True)
        return _ph(f'<a href="{href}">{label}</a>')

    body = _MD_LINK.sub(_md_link, body)

    def _bare(match: re.Match[str]) -> str:
        raw = match.group(1)
        url = raw.rstrip(".,);]")
        trailing = raw[len(url) :]
        href = html.escape(url, quote=True)
        return _ph(f'<a href="{href}">{_escape(url)}</a>') + trailing

    body = _BARE_URL.sub(_bare, body)

    body = _escape(body)

    lines_out: list[str] = []
    for line in body.split("\n"):
        match = _HEADING.match(line)
        if match:
            lines_out.append(f"<b>{match.group(2).strip()}</b>")
        else:
            lines_out.append(line)
    body = "\n".join(lines_out)

    def _bold(match: re.Match[str]) -> str:
        inner = match.group(1) if match.group(1) is not None else match.group(2)
        return f"<b>{inner}</b>"

    body = _BOLD.sub(_bold, body)
    body = _ITALIC_STAR.sub(r"<i>\1</i>", body)

    for key, value in placeholders.items():
        body = body.replace(key, value)
    return body


def to_telegram_plain(text: str) -> str:
    """Escaped plain text fallback when HTML parse_mode is rejected."""
    return _escape(text.strip())


# ---------------------------------------------------------------- sending

# Telegram Bot API hard limit per message.
TELEGRAM_MESSAGE_LIMIT = 4096

_PLACEHOLDER_VALUES = frozenset({"", "your_token_here", "your_chat_id_here"})


def telegram_configured() -> bool:
    token = settings.TELEGRAM_BOT_TOKEN.strip()
    chat_id = settings.TELEGRAM_CHAT_ID.strip()
    if token in _PLACEHOLDER_VALUES or chat_id in _PLACEHOLDER_VALUES:
        return False
    return bool(token and chat_id)


def split_telegram_text(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Split text into Telegram-safe chunks, preferring paragraph and line breaks."""
    body = text.strip()
    if not body:
        return [""]
    if len(body) <= limit:
        return [body]

    chunks: list[str] = []
    remaining = body
    min_break = max(limit // 4, 200)

    while remaining:
        if len(remaining) <= limit:
            chunks.append(remaining)
            break

        window = remaining[:limit]
        split_at = window.rfind("\n\n")
        if split_at < min_break:
            split_at = window.rfind("\n")
        if split_at < min_break:
            split_at = limit

        chunk = remaining[:split_at].rstrip()
        remaining = remaining[split_at:].lstrip()
        if not chunk:
            chunk = remaining[:limit]
            remaining = remaining[len(chunk) :].lstrip()
        chunks.append(chunk)

    if len(chunks) <= 1:
        return chunks

    total = len(chunks)
    return [chunk if index == 0 else f"({index + 1}/{total})\n{chunk}" for index, chunk in enumerate(chunks)]


async def _post_telegram_chunk(client: httpx.AsyncClient, url: str, chunk: str) -> None:
    html_body = to_telegram_html(chunk)
    response = await client.post(
        url,
        json={
            "chat_id": settings.TELEGRAM_CHAT_ID,
            "text": html_body,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
    )
    if response.status_code == 400:
        logger.warning(
            "Telegram HTML rejected (%s); retrying as plain text",
            response.text[:200],
        )
        response = await client.post(
            url,
            json={
                "chat_id": settings.TELEGRAM_CHAT_ID,
                "text": to_telegram_plain(chunk),
                "disable_web_page_preview": True,
            },
        )
    response.raise_for_status()


async def send_telegram_message(text: str) -> None:
    """Send a message to the configured Telegram chat (splits when over 4096 chars)."""
    if not telegram_configured():
        raise RuntimeError("Telegram is not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")

    chunks = split_telegram_text(text)
    url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"
    async with httpx.AsyncClient(timeout=20.0) as client:
        for chunk in chunks:
            await _post_telegram_chunk(client, url, chunk)
    logger.info(
        "Telegram message sent (%d chars, %d part(s))",
        len(text),
        len(chunks),
    )


async def reply_telegram_text(
    message: Message,
    text: str,
    *,
    disable_web_page_preview: bool = True,
) -> None:
    """Reply in-chat, splitting long Advisor answers across multiple messages."""
    chunks = split_telegram_text(text)
    for chunk in chunks:
        html_body = to_telegram_html(chunk)
        try:
            await message.reply_text(
                html_body,
                parse_mode="HTML",
                disable_web_page_preview=disable_web_page_preview,
            )
        except BadRequest as exc:
            logger.warning("Telegram HTML reply rejected (%s); retrying plain", exc)
            await message.reply_text(
                to_telegram_plain(chunk),
                disable_web_page_preview=disable_web_page_preview,
            )
    if len(chunks) > 1:
        logger.info("Telegram reply split into %d part(s) (%d chars total)", len(chunks), len(text))
