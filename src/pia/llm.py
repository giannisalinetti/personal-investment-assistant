"""Chat models for the Monitor and the Advisor (Ollama, Anthropic, OpenAI-compatible).

Models come from LangChain's ``init_chat_model``. Tracing is a callback handler on each
model (``GenAITracer``), so it follows the model through ``bind_tools`` and
``with_structured_output`` and covers sync, async and streaming calls alike.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.outputs import LLMResult
from opentelemetry.trace import Span, Status, StatusCode

from pia.config import settings
from pia.telemetry import get_tracer, set_gen_ai_attributes

logger = logging.getLogger(__name__)

OPENAI_PROVIDERS = frozenset({"openai", "openai-compatible", "vllm"})


class GenAITracer(BaseCallbackHandler):
    """One OpenTelemetry span per chat-model call, with GenAI attributes and token usage."""

    def __init__(self, *, provider: str, model: str, role: str) -> None:
        self.provider = provider
        self.model = model
        self.role = role
        self._spans: dict[UUID, Span] = {}

    def on_chat_model_start(
        self, serialized: dict[str, Any], messages: list[list[Any]], *, run_id: UUID, **kwargs: Any
    ) -> None:
        span = get_tracer().start_span(f"gen_ai.chat.{self.role}", attributes={"pia.llm.role": self.role})
        set_gen_ai_attributes(span, provider=self.provider, model=self.model, operation="chat")
        self._spans[run_id] = span

    def on_llm_end(self, response: LLMResult, *, run_id: UUID, **kwargs: Any) -> None:
        span = self._spans.pop(run_id, None)
        if span is None:
            return
        usage = _usage(response)
        if usage.get("input_tokens") is not None:
            span.set_attribute("gen_ai.usage.input_tokens", usage["input_tokens"])
        if usage.get("output_tokens") is not None:
            span.set_attribute("gen_ai.usage.output_tokens", usage["output_tokens"])
        span.end()

    def on_llm_error(self, error: BaseException, *, run_id: UUID, **kwargs: Any) -> None:
        span = self._spans.pop(run_id, None)
        if span is None:
            return
        span.record_exception(error)
        span.set_status(Status(StatusCode.ERROR, str(error)))
        span.end()


def _usage(response: LLMResult) -> dict[str, Any]:
    for generations in response.generations:
        for generation in generations:
            message = getattr(generation, "message", None)
            if usage := getattr(message, "usage_metadata", None):
                return dict(usage)
    return {}


def _model_args(
    provider: str, *, temperature: float, reasoning: bool, num_ctx: int, num_predict: int
) -> tuple[str, str, dict[str, Any]]:
    """(model id, init_chat_model provider, provider kwargs)."""
    if provider == "ollama":
        return (
            settings.OLLAMA_MODEL,
            "ollama",
            {
                "base_url": settings.OLLAMA_BASE_URL,
                "temperature": temperature,
                "reasoning": reasoning,
                "num_ctx": num_ctx,
                "num_predict": num_predict,
            },
        )
    if provider == "anthropic":
        if not settings.ANTHROPIC_API_KEY.strip():
            raise RuntimeError("ANTHROPIC_API_KEY is required for Anthropic provider")
        # No temperature: current Claude models reject sampling parameters with a 400.
        return (
            settings.ANTHROPIC_MODEL,
            "anthropic",
            {"api_key": settings.ANTHROPIC_API_KEY, "max_tokens": num_predict},
        )
    if provider in OPENAI_PROVIDERS:
        if not settings.OPENAI_API_KEY.strip() and not settings.OPENAI_BASE_URL.strip():
            raise RuntimeError("OPENAI_API_KEY (or OPENAI_BASE_URL for local OpenAI-compatible) is required")
        kwargs: dict[str, Any] = {"max_tokens": num_predict}
        if settings.OPENAI_BASE_URL.strip():
            # Self-hosted (vLLM) honours temperature; current OpenAI reasoning models reject it.
            kwargs["temperature"] = temperature
        if settings.OPENAI_API_KEY.strip():
            kwargs["api_key"] = settings.OPENAI_API_KEY
        else:
            kwargs["api_key"] = "not-needed"  # local OpenAI-compatible servers ignore it
        if settings.OPENAI_BASE_URL.strip():
            kwargs["base_url"] = settings.OPENAI_BASE_URL
        return settings.OPENAI_MODEL, "openai", kwargs
    raise RuntimeError(f"Unknown LLM provider: {provider!r} (use ollama|anthropic|openai|vllm)")


def build_chat_model(
    provider: str,
    *,
    role: str,
    temperature: float,
    reasoning: bool = False,
    num_ctx: int,
    num_predict: int,
) -> BaseChatModel:
    name = provider.strip().lower() or "ollama"
    model, model_provider, kwargs = _model_args(
        name, temperature=temperature, reasoning=reasoning, num_ctx=num_ctx, num_predict=num_predict
    )
    tracer = GenAITracer(provider=model_provider, model=model, role=role)
    return init_chat_model(model, model_provider=model_provider, callbacks=[tracer], **kwargs)


def get_llm(temperature: float = 0.1) -> BaseChatModel:
    """Monitor pipeline — fast structured calls."""
    return build_chat_model(
        settings.resolved_monitor_provider(),
        role="monitor",
        temperature=temperature,
        num_ctx=settings.OLLAMA_NUM_CTX,
        num_predict=settings.OLLAMA_NUM_PREDICT,
    )


def get_advisor_llm(temperature: float = 0.3) -> BaseChatModel:
    """Advisor mode — optional chain-of-thought when using Ollama."""
    provider = settings.resolved_advisor_provider()
    return build_chat_model(
        provider,
        role="advisor",
        temperature=temperature,
        reasoning=settings.OLLAMA_ADVISOR_REASONING if provider == "ollama" else False,
        num_ctx=settings.OLLAMA_ADVISOR_NUM_CTX,
        num_predict=settings.OLLAMA_ADVISOR_NUM_PREDICT,
    )


def structured(llm: Any, schema: Any) -> Any:
    """``llm.with_structured_output(schema)``, using native JSON-schema output on Anthropic:
    current Claude models reject the forced tool_choice of LangChain's default method."""
    from langchain_anthropic import ChatAnthropic

    if isinstance(llm, ChatAnthropic):
        return llm.with_structured_output(schema, method="json_schema")
    return llm.with_structured_output(schema)
