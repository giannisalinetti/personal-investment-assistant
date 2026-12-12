"""Shared fixtures: a scripted chat model for the Advisor graph (no network, no LLM)."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableLambda
from pydantic import Field


class FakeAdvisorModel(BaseChatModel):
    """Replays scripted replies.

    - ``replies``: AIMessages for plain / tool-bound calls (tool_calls survive streaming).
    - ``structured``: objects returned by ``with_structured_output(...)`` calls, in order;
      an Exception instance is raised instead.
    - ``prompts`` / ``structured_prompts`` record what the graph sent.
    """

    replies: list[AIMessage] = Field(default_factory=list)
    structured: list[Any] = Field(default_factory=list)
    prompts: list[list[BaseMessage]] = Field(default_factory=list)
    structured_prompts: list[Any] = Field(default_factory=list)
    bound_tools: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "fake-advisor"

    def _next(self, messages: list[BaseMessage]) -> AIMessage:
        self.prompts.append(messages)
        if not self.replies:
            raise AssertionError("FakeAdvisorModel: no scripted reply left")
        return self.replies.pop(0)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._next(messages))])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs) -> Iterator[ChatGenerationChunk]:
        message = self._next(messages)
        if message.tool_calls:
            chunks = [
                {"name": call["name"], "args": json.dumps(call["args"]), "id": call["id"], "index": i}
                for i, call in enumerate(message.tool_calls)
            ]
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_call_chunks=chunks))
            return
        for piece in re.split(r"(?<=\s)", str(message.content)):
            if piece:
                yield ChatGenerationChunk(message=AIMessageChunk(content=piece))

    def bind_tools(self, tools, **kwargs):
        self.bound_tools = [getattr(t, "name", str(t)) for t in tools]
        return self

    def with_structured_output(self, schema, **kwargs):
        async def run(prompt):
            self.structured_prompts.append(prompt)
            if not self.structured:
                raise AssertionError(f"FakeAdvisorModel: no structured reply left for {schema}")
            item = self.structured.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

        return RunnableLambda(run)


@pytest.fixture
def fake_llm() -> FakeAdvisorModel:
    return FakeAdvisorModel()


@pytest.fixture(autouse=True)
def _no_real_telegram(monkeypatch):
    """Tests never reach the real bot from .env (no polling, no messages)."""
    from pia.config import settings

    monkeypatch.setattr(settings, "TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setattr(settings, "TELEGRAM_CHAT_ID", "")
