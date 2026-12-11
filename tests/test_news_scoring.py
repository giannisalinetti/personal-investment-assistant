from datetime import UTC, datetime

from pia.graphs import news
from pia.graphs.news import NewsScores, TickerNews, age_label
from pia.models import NewsView


class FakeStructured:
    def __init__(self, result) -> None:
        self.result = result
        self.prompt = ""

    async def ainvoke(self, prompt):
        self.prompt = prompt
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class FakeLLM:
    def __init__(self, result) -> None:
        self.structured = FakeStructured(result)

    def with_structured_output(self, schema):
        assert schema is NewsScores
        return self.structured


HEADLINES = {
    "ASML": [
        {"title": "ASML beats estimates", "published": "2026-12-11T10:00:00+00:00"},
        {"title": "New China export rules hit ASML", "published": "2026-12-09T09:00:00+00:00"},
    ],
    "MSFT": [{"title": "Microsoft launches model", "published": None}],
}


def test_age_label():
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    assert age_label("2026-12-11T10:00:00+00:00", now=now) == "2h ago"
    assert age_label("2026-12-09T09:00:00+00:00", now=now) == "2d ago"
    assert age_label(None, now=now) is None
    assert age_label("garbage", now=now) is None


async def test_score_news_maps_items_and_attaches_risk_age(monkeypatch):
    result = NewsScores(
        items=[
            TickerNews(ticker="asml", sentiment=-0.4, risk="China export rules", risk_headline=2),
            TickerNews(ticker="MSFT", sentiment=0.5, risk="  "),
            TickerNews(ticker="ZZZZ", sentiment=0.9),  # not asked about: ignored
        ]
    )
    fake = FakeLLM(result)
    monkeypatch.setattr(news, "get_llm", lambda temperature: fake)
    monkeypatch.setattr(news, "age_label", lambda published: "2d ago" if published else None)

    views, errors = await news.score_news(HEADLINES, [])
    assert errors == []
    assert views == {
        "ASML": NewsView(sentiment=-0.4, headlines=2, risk="China export rules (2d ago)"),
        "MSFT": NewsView(sentiment=0.5, headlines=1, risk=None),
    }
    assert "2. New China export rules hit ASML" in fake.structured.prompt
    assert "3. Microsoft launches model" in fake.structured.prompt


async def test_score_news_failure_leaves_news_out(monkeypatch):
    monkeypatch.setattr(news, "get_llm", lambda temperature: FakeLLM(RuntimeError("model down")))
    views, errors = await news.score_news(HEADLINES, [])
    assert views == {}
    assert errors == ["News scoring failed (model down)"]


async def test_no_headlines_skips_llm(monkeypatch):
    monkeypatch.setattr(news, "get_llm", lambda temperature: (_ for _ in ()).throw(AssertionError("called")))
    assert await news.score_news({}, []) == ({}, [])
