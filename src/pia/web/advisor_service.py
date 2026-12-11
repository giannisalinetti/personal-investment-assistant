"""Advisor for the web UI: Server-Sent Events over the Advisor graph."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from pia.graphs.advisor import astream_answer
from pia.web.format import render_advisor_markdown

logger = logging.getLogger(__name__)

WEB_THREAD_ID = "web"


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


async def stream_advisor(
    *,
    graph: Any,
    mode: str,
    question: str,
    lock: asyncio.Lock,
) -> AsyncIterator[str]:
    """SSE events: ``status`` (progress), ``token`` (live agent text), ``done`` or ``error``."""
    async with lock:
        try:
            async for kind, text in astream_answer(
                graph, thread_id=WEB_THREAD_ID, mode=mode, question=question
            ):
                if kind == "status":
                    yield _sse("status", {"message": text})
                elif kind == "token":
                    yield _sse("token", {"text": text})
                elif kind == "done":
                    yield _sse(
                        "done",
                        {"answer": text, "assistant_html": render_advisor_markdown(text), "mode": mode},
                    )
        except Exception as exc:
            logger.exception("Web advisor failed: %s", exc)
            yield _sse("error", {"message": f"Advisor request failed: {exc}"})
