"""Prepare the team views without the network: only the FPL calls and the calculations are replaced."""

from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import httpx
import pandas as pd
import pytest
from fixtures.web.pages import gameweek_options, squad_answer, team_state

from fpl import live
from fpl.advisers import AdviserError
from fpl.config import Settings
from fpl.live import LiveError, LiveTeams
from fpl.news import Article, PlayerNews
from fpl.storage import connect, replace_rows
from fpl.team_state import NoSquadYet


@pytest.fixture
def calls(monkeypatch):
    calls = Counter()
    state = {"deadline": datetime.now(UTC) + timedelta(hours=1)}

    def update_current(client, con):
        calls["refresh"] += 1
        replace_rows(con, "events", pd.DataFrame({"season": ["2026-27"], "gw": [18], "finished": [False]}), gw=18)
        replace_rows(con, "teams", pd.DataFrame({"season": ["2026-27"], "team_id": [1], "name": ["Arsenal"],
                                                 "short_name": ["ARS"]}), team_id=1)
        added = pd.Timestamp("2026-12-27", tz="UTC")
        replace_rows(con, "state", pd.DataFrame({
            "season": "2026-27", "gw": 18, "element": range(1, 18), "web_name": [f"Player {n}" for n in range(1, 18)],
            "team": 1, "chance": [75.0] + [None] * 16, "news": ["Knee injury"] + [""] * 15 + ["Not in a plan"],
            "news_added": [added] * 17}), gw=18)
        return {"next_gw": 18, "next_deadline": pd.Timestamp(state["deadline"]), "finished_gws": [17]}

    def current_team(con, client, entry_id):
        calls["team", entry_id] += 1
        return None, team_state()

    def build_options(context, con):
        calls["options"] += 1
        return gameweek_options()

    monkeypatch.setattr(live, "ensure_history", lambda settings, con, gws: None)
    monkeypatch.setattr(live, "load_odds", lambda settings, con, season: None)
    monkeypatch.setattr(live, "update_current", update_current)
    monkeypatch.setattr(live, "current_team", current_team)
    monkeypatch.setattr(live, "get_my_team", lambda context, con: squad_answer())
    monkeypatch.setattr(live, "build_options", build_options)
    def entry_picks(self, entry_id, gw):
        return {"active_chip": "freehit", "entry_history": {"points": 64, "event_transfers": 0, "event_transfers_cost": 4},
                "picks": [{"element": n, "position": n, "is_captain": n == 9} for n in range(1, 16)]}

    monkeypatch.setattr(live.FplClient, "entry_picks", entry_picks)
    calls.state = state
    return calls


@pytest.fixture
def settings(tmp_path):
    return Settings(entry_id=None, data_dir=tmp_path, llm_api_key="key", ask_passcode="right")


@pytest.fixture
def teams(calls, settings):
    return LiveTeams(settings)


def test_only_the_first_visit_calculates(teams, calls):
    assert teams.ready_view(1) is None

    view = teams.view(1)

    assert teams.ready_view(1) == teams.view(1) == view
    assert (calls["refresh"], calls["team", 1], calls["options"]) == (1, 1, 1)
    assert [saved.plan.title for saved in view.gameweeks["season"][0].plans] == [
        "No transfer", "No transfer", "1 transfer", "Triple Captain"]


def test_the_view_flags_the_players_in_the_plans(teams):
    [flag] = teams.view(1).flags

    assert (flag.name, flag.club, flag.chance, flag.news) == ("Player 1", "ARS", 75, "Knee injury")


def test_a_restart_keeps_the_views(teams, calls, settings):
    view = teams.view(1)
    restarted = LiveTeams(settings)

    restarted.load_saved()

    assert restarted.ready_view(1) == view
    assert len(restarted.choices) == 2
    assert calls["options"] == 1


def test_a_view_from_another_version_is_calculated_again(teams, settings):
    teams.view(1)
    with connect(settings) as con:
        con.execute("update team_views set view = '{}'")
    restarted = LiveTeams(settings)

    restarted.load_saved()

    assert restarted.ready_view(1) is None
    restarted.renew()
    assert restarted.ready_view(1)


def test_an_empty_server_has_nothing_to_load(teams):
    teams.load_saved()

    assert teams.ready_view(1) is None
    assert teams.choices == []


def test_the_background_work_renews_the_recent_teams_only(teams, calls, monkeypatch):
    monkeypatch.setattr(live, "MAX_KEPT_TEAMS", 2)
    for entry_id in (1, 2, 3):
        teams.view(entry_id)
    teams.ready_view(1)

    teams.renew()

    assert [calls["team", entry_id] for entry_id in (1, 2, 3)] == [2, 1, 2]
    assert teams.ready_view(2) is None
    assert calls["refresh"] == 2


def test_a_team_that_disappears_does_not_stop_the_others(teams, calls, monkeypatch):
    teams.view(1)
    teams.view(2)
    current_team = live.current_team

    def without_team_2(con, client, entry_id):
        if entry_id == 2:
            raise http_error(404)
        return current_team(con, client, entry_id)

    monkeypatch.setattr(live, "current_team", without_team_2)
    teams.renew()

    assert teams.ready_view(2) is None
    assert calls["team", 1] == 2


def test_the_plans_stay_after_the_deadline(teams, calls):
    teams.view(1)
    calls.state["deadline"] = datetime.now(UTC) - timedelta(minutes=1)

    teams.renew()
    view = teams.ready_view(1)

    assert view.locked
    assert view.gameweeks["season"][0].gw == 18
    assert view.models_to_ask == {"season": [], "week": []}
    assert calls["options"] == 1
    assert view.own_results == {18: live.OwnResult(60, "Player 9", "freehit", 0, list(range(1, 12)))}


def test_a_new_team_after_the_deadline_has_no_plans(teams, calls):
    calls.state["deadline"] = datetime.now(UTC) - timedelta(minutes=1)

    assert teams.view(1).gameweeks == {"season": [], "week": []}


def test_the_number_of_new_teams_is_limited(teams, monkeypatch):
    monkeypatch.setattr(live, "MAX_NEW_TEAMS", 1)
    teams.view(1)

    with pytest.raises(LiveError, match="Too many new teams"):
        teams.view(2)
    assert teams.view(1)


def test_a_busy_server_answers_the_known_teams(teams, monkeypatch):
    teams.view(1)
    monkeypatch.setattr(live, "MAX_WAIT_S", 0.01)

    with teams._lock:
        assert teams.view(1)
        with pytest.raises(LiveError, match="Try again in a minute"):
            teams.view(2)


def http_error(status: int) -> httpx.HTTPStatusError:
    return httpx.HTTPStatusError("", request=httpx.Request("GET", "https://fpl"), response=httpx.Response(status))


@pytest.mark.parametrize("error, message", [
    (http_error(404), "no team with the ID 1"),
    (NoSquadYet(1), "has not played a gameweek yet"),
])
def test_a_team_that_fpl_cannot_show(teams, monkeypatch, error, message):
    def current_team(con, client, entry_id):
        raise error

    monkeypatch.setattr(live, "current_team", current_team)

    with pytest.raises(LiveError, match=message):
        teams.view(1)


def test_another_http_error_is_not_hidden(teams, monkeypatch):
    def current_team(con, client, entry_id):
        raise http_error(403)

    monkeypatch.setattr(live, "current_team", current_team)

    with pytest.raises(httpx.HTTPStatusError):
        teams.view(1)


@pytest.fixture
def models(monkeypatch):
    asked = []

    def ask(settings, model, options, goal, quotes):
        asked.append(model)
        if model == "glm-5.4":
            raise AdviserError("no JSON")
        return options.plans[1]

    monkeypatch.setattr(live, "ask", ask)
    return asked


def test_each_model_chooses_once_a_day_for_a_team(teams, models):
    assert teams.ask_models(1, "right", "season") == ["GLM 5.4"]
    assert teams.ask_models(1, "right", "season") == ["GLM 5.4"]

    assert Counter(models) == {"kimi-k3.1-pro": 1, "deepseek-v4.1-flash:1214": 1, "glm-5.4": 2}
    view = teams.ready_view(1)
    assert view.models_to_ask["season"] == ["GLM 5.4"]
    assert {saved.chosen_by for saved in view.gameweeks["season"][0].plans} == {
        "", "Projection model", "Kimi K3.1 Pro", "DeepSeek V4.1 Flash"}


def test_each_goal_has_its_own_choice(teams, models):
    teams.ask_models(1, "right", "season")
    teams.ask_models(1, "right", "week")

    assert Counter(models)["kimi-k3.1-pro"] == 2


def test_the_models_read_the_manager_quotes(teams, monkeypatch):
    read = []
    monkeypatch.setattr(live, "ask", lambda settings, model, options, goal, quotes: read.append(quotes) or options.plans[1])
    monkeypatch.setattr(live, "quotes_about", lambda news, options: [f"{news} GW{options.gw}"])
    teams.news = "quotes"
    teams.ask_models(1, "right", "season")

    assert read == [["quotes GW18"]] * 3


def test_no_page_view_asks_a_model(teams, models):
    teams.view(1)
    teams.ready_view(1)
    teams.renew()

    assert models == []


def test_a_wrong_passcode_reaches_no_model(teams, models):
    for passcode in ("", "wrong", "r\u00e9"):
        with pytest.raises(LiveError, match="passcode is not correct"):
            teams.ask_models(1, passcode, "season")
    assert models == []


def test_no_model_chooses_after_the_deadline(teams, calls, models):
    calls.state["deadline"] = datetime.now(UTC) - timedelta(minutes=1)

    with pytest.raises(LiveError, match="GW18 deadline has passed"):
        teams.ask_models(1, "right", "season")
    assert models == []


@pytest.mark.parametrize("keys", [{"llm_api_key": "key"}, {"ask_passcode": "right"}])
def test_the_models_are_off_without_the_key_or_the_passcode(calls, tmp_path, keys):
    teams = LiveTeams(Settings(entry_id=None, data_dir=tmp_path, **keys))

    assert not teams.may_ask("")
    assert not teams.may_ask("right")


def test_the_model_answers_have_a_daily_limit(teams, models, monkeypatch):
    monkeypatch.setattr(live, "MAX_MODEL_ANSWERS_PER_DAY", 4)
    teams.ask_models(1, "right", "season")

    with pytest.raises(LiveError, match="enough questions for today"):
        teams.ask_models(2, "right", "season")
    assert len(models) == 3


@pytest.fixture
def press(teams, settings, monkeypatch):
    """One article about Arsenal, with one claim about Player 1."""
    searches = []
    article = Article(url="https://example.com/a", title="Team news", published_at=datetime.now(UTC), text="He is out.")
    claim = PlayerNews(element_id=1, claim="ruled_out", speaker="Mikel Arteta", quote="He is out.", url=article.url,
                       published_at=article.published_at)

    def find_articles(settings, club, deadline):
        searches.append(club)
        return [article]

    monkeypatch.setattr(live, "find_articles", find_articles)
    monkeypatch.setattr(live, "read_article", lambda settings, club, article, players: [claim])
    teams._settings = replace(settings, tavily_api_key="key")
    return searches


def test_the_press_news_is_read_twice_a_day_at_most(teams, press):
    teams.renew()
    teams.read_news()
    teams.read_news()

    assert press == ["Arsenal"]
    assert teams.news[1][0].quote == "He is out."
    clubs, checked_at = teams.news_check
    assert clubs == 1
    assert datetime.now(UTC) - checked_at < timedelta(minutes=1)


def test_no_news_search_outside_the_last_days_before_the_deadline(teams, calls, press):
    for deadline in (datetime.now(UTC) + timedelta(days=4), datetime.now(UTC) - timedelta(minutes=1)):
        calls.state["deadline"] = deadline
        teams.renew()
        teams.read_news()

    assert press == []


def test_a_failed_search_is_tried_again(teams, press, monkeypatch):
    working = live.find_articles

    def broken(settings, club, deadline):
        raise http_error(500)

    monkeypatch.setattr(live, "find_articles", broken)
    teams.renew()
    teams.read_news()
    monkeypatch.setattr(live, "find_articles", working)
    teams.read_news()

    assert press == ["Arsenal"]


def test_no_key_means_no_search(teams, press, settings):
    teams._settings = settings
    teams.renew()
    teams.read_news()

    assert press == [] and teams.news == {} and teams.news_check is None
