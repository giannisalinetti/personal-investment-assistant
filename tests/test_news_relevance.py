from pia.graphs import news
from pia.tools.news_fetcher import filter_relevant_articles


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


def test_headline_budget_is_shared_round_robin():
    relevant = {
        "AAPL": [{"title": f"a{i}"} for i in range(5)],
        "MSFT": [{"title": f"m{i}"} for i in range(5)],
        "ANT": [{"title": "x0"}],
        "VWCE.DE": [],
    }
    picked = news.pick_headlines(relevant, per_ticker=3, total=5)
    assert {t: [a["title"] for a in items] for t, items in picked.items()} == {
        "AAPL": ["a0", "a1"],
        "MSFT": ["m0", "m1"],
        "ANT": ["x0"],  # the last ticker with news still gets its headline
    }
    assert news.pick_headlines(relevant, per_ticker=2, total=99)["AAPL"] == [{"title": "a0"}, {"title": "a1"}]


async def test_monitor_search_includes_company_names(monkeypatch):
    from pia.config import WatchlistEntry

    seen: list[list[str]] = []

    async def fake_fetch(feeds):
        seen.append(feeds)
        return [{"title": "Fire ants spread"}, {"title": "Anthropic signs deal"}], []

    monkeypatch.setattr(news, "fetch_all_feeds", fake_fetch)
    entry = WatchlistEntry(ticker="ANT", name="Anthropic, PBC", asset_class="stock")
    headlines, _ = await news.collect_headlines([entry])
    feeds = seen[0]
    assert "q=ANT%20OR%20Anthropic" in feeds[0]  # one short search per ticker
    assert [a["title"] for a in headlines["ANT"]] == ["Anthropic signs deal"]


async def test_fetch_all_feeds_dedupes_and_keeps_going_on_errors(monkeypatch):
    from pia.tools import news_fetcher

    async def fake_feed(url, *, client, window_hours):
        if url == "bad":
            raise RuntimeError("boom")
        return [{"title": "Same story", "link": "https://x/1"}, {"title": url, "link": f"https://x/{url}"}]

    monkeypatch.setattr(news_fetcher, "fetch_feed", fake_feed)
    articles, errors = await news_fetcher.fetch_all_feeds(["a", "bad", "b"])
    assert [a["title"] for a in articles] == ["Same story", "a", "b"]
    assert len(errors) == 1 and "boom" in errors[0]
