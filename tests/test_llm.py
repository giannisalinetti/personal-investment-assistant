import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

from pia import llm
from pia.config import settings


@pytest.fixture
def spans(monkeypatch):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(llm, "get_tracer", lambda: provider.get_tracer("test"))
    return exporter


def _build(provider, **kw):
    return llm.build_chat_model(
        provider, role="advisor", temperature=0.3, num_ctx=4096, num_predict=512, **kw
    )


def test_ollama_model(monkeypatch):
    monkeypatch.setattr(settings, "OLLAMA_MODEL", "qwen3:8b")
    model = _build("ollama", reasoning=True)
    assert isinstance(model, ChatOllama)
    assert (model.model, model.num_ctx, model.num_predict, model.reasoning) == ("qwen3:8b", 4096, 512, True)
    assert isinstance(model.callbacks[0], llm.GenAITracer)


def test_anthropic_model_sends_no_temperature(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-test")
    model = _build("anthropic")
    assert isinstance(model, ChatAnthropic)
    assert model.temperature is None and model.max_tokens == 512


def test_anthropic_requires_key(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        _build("anthropic")


@pytest.mark.parametrize("provider", ["openai", "vllm", "openai-compatible"])
def test_openai_compatible_models(monkeypatch, provider):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "http://vllm:8000/v1")
    monkeypatch.setattr(settings, "OPENAI_MODEL", "Qwen/Qwen3-8B")
    model = _build(provider)
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "Qwen/Qwen3-8B" and model.openai_api_base == "http://vllm:8000/v1"


def test_unknown_provider():
    with pytest.raises(RuntimeError, match="Unknown LLM provider"):
        _build("gemini")


class Answer(BaseModel):
    text: str


def test_structured_uses_json_schema_on_anthropic(monkeypatch):
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "sk-test")
    calls = []
    monkeypatch.setattr(
        ChatAnthropic, "with_structured_output", lambda self, schema, **kw: calls.append(kw) or "runnable"
    )
    assert llm.structured(_build("anthropic"), Answer) == "runnable"
    assert calls == [{"method": "json_schema"}]


def test_structured_keeps_default_method_elsewhere():
    calls = []

    class Fake:
        def with_structured_output(self, schema, **kw):
            calls.append(kw)
            return "runnable"

    assert llm.structured(Fake(), Answer) == "runnable"
    assert calls == [{}]


def _traced_fake(responses):
    tracer = llm.GenAITracer(provider="ollama", model="qwen3:8b", role="monitor")
    return FakeListChatModel(responses=responses, callbacks=[tracer])


def test_tracer_records_sync_and_bound_calls(spans):
    model = _traced_fake(["one", "two"])
    model.invoke("hi")
    model.bind(stop=["x"]).invoke("again")  # bound runnables keep the model's callbacks
    names = [s.name for s in spans.get_finished_spans()]
    assert names == ["gen_ai.chat.monitor", "gen_ai.chat.monitor"]
    attrs = spans.get_finished_spans()[0].attributes
    assert attrs["gen_ai.provider.name"] == "ollama" and attrs["gen_ai.request.model"] == "qwen3:8b"


async def test_tracer_records_async_and_streaming_calls(spans):
    model = _traced_fake(["one", "two"])
    await model.ainvoke("hi")
    async for _ in model.astream("stream"):
        pass
    assert len(spans.get_finished_spans()) == 2


def test_tracer_marks_errors(spans):
    from opentelemetry.trace import StatusCode

    model = _traced_fake([])  # FakeListChatModel raises when it runs out of responses
    with pytest.raises(Exception):  # noqa: B017
        model.invoke("hi")
    (span,) = spans.get_finished_spans()
    assert span.status.status_code == StatusCode.ERROR


def test_openai_cloud_sends_no_temperature(monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "sk-test")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "")
    monkeypatch.setattr(settings, "OPENAI_MODEL", "gpt-6.2-sol")
    model = _build("openai")
    assert model.model_name == "gpt-6.2-sol" and model.temperature is None


def test_self_hosted_keeps_temperature(monkeypatch):
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "OPENAI_BASE_URL", "http://vllm:8000/v1")
    assert _build("vllm").temperature == 0.3
