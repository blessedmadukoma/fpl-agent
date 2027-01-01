"""A claim about a player is shown only when the article supports it."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pandas as pd
import pytest
from fixtures.web.pages import gameweek_options

from fpl import news
from fpl.advisers import Quote
from fpl.config import Settings
from fpl.news import Article, PlayerNews, find_articles, quotes_about, read_article

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
ARTICLE = Article(url="https://www.arsenal.com/a", title="Team news", published_at=NOW,
                  text="Mikel Arteta said:\n \u201cSaka won\u2019t be   ready for Tuesday.\u201d Gabriel trained.")
CLAIM = {"player": "Saka", "claim": "ruled_out", "speaker": "Mikel Arteta", "quote": "Saka won't be ready for Tuesday."}


@pytest.fixture
def settings(tmp_path):
    return Settings(entry_id=None, data_dir=tmp_path, tavily_api_key="key", llm_api_key="key")


@pytest.fixture
def read(settings, monkeypatch):
    def read(*claims, answer=None, news_added=pd.NaT):
        players = pd.DataFrame({"element": [1, 2, 3, 4], "web_name": ["Saka", "Martinez", "Martinez", "Gabriel"], "news_added": news_added})
        monkeypatch.setattr(news, "ask_json", lambda settings, model, question: answer or json.dumps({"claims": claims}))
        return read_article(settings, "Arsenal", ARTICLE, players)
    return read


def test_an_exact_quote_is_kept_with_its_source(read):
    [item] = read(CLAIM)

    assert (item.element_id, item.claim, item.speaker, item.url) == (1, "ruled_out", "Mikel Arteta", "https://www.arsenal.com/a")


@pytest.mark.parametrize("change", [
    {"quote": "Saka will never play again."},
    {"quote": "Saka"},
    {"player": "Haaland"},
    {"player": "Martinez"},
    {"speaker": "Pep Guardiola"},
    {"speaker": ""},
    {"player": "Gabriel"},
])
def test_an_unsupported_claim_is_dropped(read, change):
    assert read(CLAIM | change) == []


@pytest.mark.parametrize(("name", "quote", "named"), [
    ("B.Fernandes", "We're going with no new issues", False), ("B.Fernandes", "Fernandes is out for Tuesday", True),
    ("Muharemović", "Muharemovic trained today", True), ("Alisson", "Alis is fine", False)])
def test_the_quote_must_name_the_player(name, quote, named):
    assert news._names_player(news.Claim(player=name, claim="doubt", speaker="A Manager", quote=quote)) == named


def test_newer_fpl_news_replaces_the_claim(read):
    assert read(CLAIM, news_added=pd.Timestamp(NOW + timedelta(hours=1))) == []


@pytest.mark.parametrize("answer", ["no json", '{"claims": [{"player": "Saka", "claim": "90% likely"}]}'])
def test_an_invalid_answer_gives_no_news(read, answer):
    assert read(answer=answer) == []


def test_only_articles_from_the_last_60_hours_are_used(settings, monkeypatch):
    sent = {}
    results = [
        {"url": "https://www.arsenal.com/new", "title": "New", "published_date": "Tue, 29 Dec 2026 08:00:00 GMT",
         "raw_content": "Long text", "content": "Short"},
        {"url": "https://www.arsenal.com/old", "title": "Old", "published_date": "Sat, 26 Dec 2026 08:00:00 GMT",
         "raw_content": None, "content": "Short"},
        {"url": "https://arsenal.com.example.org/copy", "title": "Copy", "published_date": "Tue, 29 Dec 2026 08:00:00 GMT",
         "raw_content": "Old text with a new date", "content": "Short"},
    ]

    def post(url, **request):
        sent.update(request)
        return httpx.Response(200, json={"results": results}, request=httpx.Request("POST", url))

    monkeypatch.setattr(news.httpx, "post", post)

    [article] = find_articles(settings, "Arsenal", NOW + timedelta(hours=6))

    assert (article.title, article.text) == ("New", "Long text")
    assert sent["json"]["start_date"] == "2026-12-27"
    assert sent["headers"] == {"Authorization": "Bearer key"}


def test_the_models_get_the_newest_quote_about_each_player_in_the_plans():
    def said(element, quote):
        return PlayerNews(element_id=element, claim="doubt", speaker="A Manager", quote=quote, url=ARTICLE.url, published_at=NOW)

    found = {13: [said(13, "Player 13 is tired."), said(13, "Player 13 is fine.")], 99: [said(99, "Player 99 is out.")]}

    assert quotes_about(found, gameweek_options()) == [
        Quote(speaker="A Manager", player="Player 13", day="29 December", text="Player 13 is tired.")]
