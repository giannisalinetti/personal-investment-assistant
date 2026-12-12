from pia.graphs import news
from pia.tools.news_fetcher import filter_relevant_articles, watchlist_google_news_feed


def _titles(articles, **kw):
    return [a["title"] for a in filter_relevant_articles(articles, **kw)]


def test_short_ticker_does_not_match_ordinary_words():
    articles = [
        {"title": "Fire ants invade Texas homes"},
        {"title": "Giant plant wants more water"},
        {"title": "Anthropic raises prices on Claude"},
        {"title": "ANT shares jump after earnings"},
        {"title": "Why $ANT is rallying"},
    ]
    got = _titles(articles, ticker="ANT", company_name="Anthropic, PBC")
    assert got == [
        "Anthropic raises prices on Claude",
        "ANT shares jump after earnings",
        "Why $ANT is rallying",
    ]


def test_mu_does_not_match_music_but_matches_micron():
    articles = [
        {"title": "Music streaming grows"},
        {"title": "MU slides"},
        {"title": "micron technology beats estimates"},
    ]
    assert _titles(articles, ticker="MU", company_name="Micron Technology Inc") == [
        "MU slides",
        "micron technology beats estimates",
    ]


def test_exchange_suffix_matches_base_symbol():
    articles = [{"title": "VWCE inflows hit a record"}, {"title": "VWCEX is a different fund"}]
    assert _titles(articles, ticker="VWCE.DE", company_name="Vanguard FTSE All-World") == [
        "VWCE inflows hit a record"
    ]


def test_watchlist_feed_quotes_multiword_terms():
    url = watchlist_google_news_feed(["MSFT", "Microsoft", "Micron Technology"])
    assert "q=MSFT%20OR%20Microsoft%20OR%20%22Micron%20Technology%22" in url


async def test_monitor_search_includes_company_names(monkeypatch):
    from pia.config import WatchlistEntry

    seen: list[list[str]] = []

    async def fake_fetch(feeds):
        seen.append(feeds)
        return [{"title": "Fire ants spread"}, {"title": "Anthropic signs deal"}], []

    monkeypatch.setattr(news, "fetch_all_feeds", fake_fetch)
    entry = WatchlistEntry(ticker="ANT", name="Anthropic, PBC", asset_class="stock")
    headlines, _ = await news.collect_headlines([entry])
    assert "Anthropic" in seen[0][0]
    assert [a["title"] for a in headlines["ANT"]] == ["Anthropic signs deal"]
