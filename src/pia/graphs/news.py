"""Monitor news step: fetch feeds once, one batched structured LLM call -> NewsView per ticker."""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from pydantic import BaseModel, Field

from pia.config import AssetClass, WatchlistEntry, settings
from pia.llm import get_llm, structured
from pia.models import NewsView
from pia.skills import format_monitor_skills_block, select_monitor_skills
from pia.tools.news_fetcher import (
    fetch_all_feeds,
    filter_relevant_articles,
    ticker_google_news_feed,
)

logger = logging.getLogger(__name__)


class TickerNews(BaseModel):
    ticker: str
    sentiment: float = Field(ge=-1.0, le=1.0, description="-1 very negative .. +1 very positive for holders")
    risk: str | None = Field(
        default=None,
        description="Main concrete downside risk in at most 6 words, or null if none",
    )
    risk_headline: int | None = Field(default=None, description="Number of the headline the risk comes from")


class NewsScores(BaseModel):
    items: list[TickerNews]


def age_label(published: str | None, *, now: datetime | None = None) -> str | None:
    if not published:
        return None
    try:
        when = datetime.fromisoformat(published)
    except ValueError:
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    hours = ((now or datetime.now(UTC)) - when).total_seconds() / 3600
    return f"{max(1, round(hours))}h ago" if hours < 24 else f"{round(hours / 24)}d ago"


async def collect_headlines(entries: list[WatchlistEntry]) -> tuple[dict[str, list[dict]], list[str]]:
    # One short Google News search per ticker (symbol OR company name), fetched in parallel.
    # A single combined query for the whole watchlist gets long enough that Google returns
    # nothing, and symbols alone miss stories that only name the company.
    feeds = [ticker_google_news_feed(e.ticker, e.name) for e in entries]
    feeds += [url for url in settings.rss_feed_list if url not in feeds]
    articles, errors = await fetch_all_feeds(feeds)
    relevant = {
        e.ticker: filter_relevant_articles(articles, ticker=e.ticker, company_name=e.name) for e in entries
    }
    return pick_headlines(
        relevant, per_ticker=settings.MAX_NEWS_HEADLINES_PER_TICKER, total=settings.MAX_NEWS_HEADLINES_TOTAL
    ), errors


def pick_headlines(relevant: dict[str, list[dict]], *, per_ticker: int, total: int) -> dict[str, list[dict]]:
    """Share the headline budget round-robin, so every ticker with news gets some before
    any ticker gets more (in watchlist order, the first tickers used to take it all)."""
    out: dict[str, list[dict]] = {}
    budget = total
    for depth in range(per_ticker):
        for ticker, items in relevant.items():
            if budget <= 0:
                return out
            if depth < len(items):
                out.setdefault(ticker, []).append(items[depth])
                budget -= 1
    return out


def _prompt(headlines: dict[str, list[dict]], classes: set[AssetClass]) -> str:
    lines = [
        "Score recent news for an investor holding each ticker.",
        "sentiment: -1 (very negative) .. +1 (very positive); ignore macro noise unrelated to the ticker.",
        "risk: only if a headline names a concrete downside risk, at most 6 words, else null.",
        "Return one item per ticker listed below.",
    ]
    skills = format_monitor_skills_block(select_monitor_skills(asset_classes=classes, include_news=True))
    if skills:
        lines += ["", skills]
    number = 0
    for ticker, items in headlines.items():
        lines += ["", f"[{ticker}]"]
        for article in items:
            number += 1
            lines.append(f"{number}. {article['title']}")
    return "\n".join(lines)


async def score_news(
    headlines: dict[str, list[dict]], entries: list[WatchlistEntry]
) -> tuple[dict[str, NewsView], list[str]]:
    """One structured LLM call for all tickers; failures leave news out of decide()."""
    if not headlines:
        return {}, []
    numbered: list[dict] = [article for items in headlines.values() for article in items]
    classes = {e.asset_class for e in entries if e.ticker in headlines}
    try:
        llm = structured(get_llm(temperature=0.0), NewsScores)
        result = await llm.ainvoke(_prompt(headlines, classes))
    except Exception as exc:
        message = f"News scoring failed ({exc})"
        logger.warning(message)
        return {}, [message]

    views: dict[str, NewsView] = {}
    scored = result.items if isinstance(result, NewsScores) else []
    for item in scored:
        ticker = item.ticker.strip().upper()
        match = next((t for t in headlines if t.upper() == ticker), None)
        if match is None:
            continue
        risk = item.risk.strip() if item.risk and item.risk.strip() else None
        if risk and item.risk_headline and 1 <= item.risk_headline <= len(numbered):
            age = age_label(numbered[item.risk_headline - 1].get("published"))
            if age:
                risk = f"{risk} ({age})"
        views[match] = NewsView(sentiment=item.sentiment, headlines=len(headlines[match]), risk=risk)
    return views, []
