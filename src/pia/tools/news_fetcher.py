"""RSS feed fetching via httpx + feedparser."""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote

import feedparser
import httpx

logger = logging.getLogger(__name__)

NEWS_WINDOW_HOURS = 24


def short_company_name(company_name: str | None) -> str:
    """'Microsoft Corp.' -> 'Microsoft' (for search terms and relevance checks)."""
    if not company_name:
        return ""
    return company_name.split(" Corp")[0].split(" Inc")[0].split(",")[0].strip()


def ticker_query_terms(
    ticker: str, company_name: str | None = None, *, asset_class: str | None = None
) -> list[str]:
    """Search terms for one instrument: symbol, short company name, asset-class hint."""
    terms = [ticker]
    short_name = short_company_name(company_name)
    if short_name and short_name.lower() not in ticker.lower():
        terms.append(short_name)
    if asset_class == "etf":
        terms.append("ETF")
    elif asset_class == "etc":
        terms.append("commodity")
        terms.append("ETC")
    return terms


def ticker_google_news_feed(
    ticker: str,
    company_name: str | None = None,
    *,
    asset_class: str | None = None,
) -> str:
    """Build a Google News RSS URL for one ticker (Advisor fresh-news lookup)."""
    query = quote(" OR ".join(ticker_query_terms(ticker, company_name, asset_class=asset_class)))
    return f"https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"


def dated_google_news_feed(terms: list[str], start: date, end: date) -> str:
    """Google News RSS search limited to [start, end] (inclusive) via after:/before: operators."""
    query = quote(
        f"({' OR '.join(terms)}) after:{start - timedelta(days=1)} before:{end + timedelta(days=1)}"
    )
    return f"https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en"


def split_publisher(title: str, publisher: str | None) -> str:
    """Drop the trailing ' - Publisher' Google News appends to every title."""
    if publisher and title.endswith(f" - {publisher}"):
        return title[: -len(publisher) - 3].rstrip()
    return title


async def fetch_feed(
    url: str,
    *,
    client: httpx.AsyncClient | None = None,
    window_hours: int | None = NEWS_WINDOW_HOURS,
) -> list[dict]:
    """Fetch and parse one RSS feed URL (``window_hours=None`` keeps every item)."""
    owns_client = client is None
    client = client or httpx.AsyncClient(timeout=20.0, follow_redirects=True)
    try:
        response = await client.get(url)
        response.raise_for_status()
        parsed = feedparser.parse(response.text)
        articles: list[dict] = []
        for entry in parsed.entries:
            published = _entry_datetime(entry)
            if published and window_hours is not None and not _is_within_window(published, window_hours):
                continue
            # Google News items name the real publisher in <source>; the feed title is the query.
            publisher = (entry.get("source") or {}).get("title")
            articles.append(
                {
                    "title": split_publisher(entry.get("title", "").strip(), publisher),
                    "summary": entry.get("summary", entry.get("description", "")).strip(),
                    "link": entry.get("link", ""),
                    "published": published.isoformat() if published else None,
                    "source": publisher or parsed.feed.get("title", url),
                }
            )
        return articles
    finally:
        if owns_client:
            await client.aclose()


async def fetch_all_feeds(
    urls: list[str],
    *,
    window_hours: int = NEWS_WINDOW_HOURS,
) -> tuple[list[dict], list[str]]:
    """Fetch articles from all configured RSS feeds.

    Returns (articles, errors). Individual feed failures are non-fatal.
    """
    articles: list[dict] = []
    errors: list[str] = []
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        results = await asyncio.gather(
            *(fetch_feed(url, client=client, window_hours=window_hours) for url in urls),
            return_exceptions=True,
        )
    seen: set[str] = set()
    for url, result in zip(urls, results, strict=True):
        if isinstance(result, BaseException):
            message = f"RSS feed failed ({url}): {result}"
            logger.warning(message)
            errors.append(message)
            continue
        logger.info("Fetched %d recent articles from %s", len(result), url)
        for article in result:
            key = str(article.get("link") or article.get("title") or "")
            if key and key in seen:
                continue  # the same story from several ticker searches
            seen.add(key)
            articles.append(article)
    return articles, errors


async def fetch_ticker_headlines(
    ticker: str,
    company_name: str,
    *,
    window_hours: int,
    limit: int,
    asset_class: str | None = None,
) -> tuple[list[dict], list[str]]:
    """Fetch fresh Google News headlines for a single ticker."""
    url = ticker_google_news_feed(ticker, company_name, asset_class=asset_class)
    try:
        articles = await fetch_feed(url, window_hours=window_hours)
        return articles[:limit], []
    except Exception as exc:
        message = f"Fresh news fetch failed for {ticker}: {exc}"
        logger.warning(message)
        return [], [message]


def _whole_word(term: str, *, ignore_case: bool) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w.]){re.escape(term)}(?![\w])", re.IGNORECASE if ignore_case else 0)


def filter_relevant_articles(
    articles: list[dict],
    *,
    ticker: str,
    company_name: str,
) -> list[dict]:
    """Keep articles naming the ticker symbol or the company as a whole word.

    The symbol must appear in capitals ('ANT', '$ANT', 'NASDAQ:ANT', or 'VWCE' for VWCE.DE),
    so short tickers do not match ordinary words ('fire ants', 'music', 'giant').
    The short company name ('Microsoft' for 'Microsoft Corp') matches in any case.
    """
    symbol = ticker.strip().upper()
    patterns = [_whole_word(symbol, ignore_case=False)]
    base = symbol.split(".")[0]
    if base != symbol and len(base) >= 3:
        patterns.append(_whole_word(base, ignore_case=False))
    name = short_company_name(company_name)
    if name and name.upper() != symbol:
        patterns.append(_whole_word(name, ignore_case=True))
    relevant: list[dict] = []
    for article in articles:
        haystack = f"{article.get('title', '')} {article.get('summary', '')}"
        if any(p.search(haystack) for p in patterns):
            relevant.append(article)
    return relevant


def _entry_datetime(entry: object) -> datetime | None:
    for attr in ("published_parsed", "updated_parsed"):
        parsed = getattr(entry, attr, None)
        if parsed:
            year, month, day, hour, minute, second = parsed[:6]
            return datetime(year, month, day, hour, minute, second, tzinfo=UTC)
    for attr in ("published", "updated"):
        raw = getattr(entry, attr, None)
        if raw:
            try:
                dt = parsedate_to_datetime(raw)
                return dt.astimezone(UTC)
            except (TypeError, ValueError):
                continue
    return None


def _is_within_window(published: datetime, window_hours: int) -> bool:
    cutoff = datetime.now(UTC) - timedelta(hours=window_hours)
    return published >= cutoff
