"""Answer the team page without the network: only the FPL calls and the calculations are replaced."""

from collections import Counter
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta

import duckdb
import httpx
import pandas as pd
import pytest
from fixtures.web.pages import gameweek_options, squad_answer, team_state

from fpl import live
from fpl.advisers import AdviserError
from fpl.config import Settings
from fpl.live import LiveError, LiveTeams
from fpl.team_state import NoSquadYet


@pytest.fixture
def calls(monkeypatch):
    calls = {"refresh": 0, "team": 0, "squad": 0, "deadline": datetime.now(UTC) + timedelta(hours=1)}

    def update_current(client, con):
        calls["refresh"] += 1
        return {"next_gw": 18, "next_deadline": pd.Timestamp(calls["deadline"]), "finished_gws": [17]}

    def current_team(con, client, entry_id):
        calls["team"] += 1
        return None, team_state()

    def get_my_team(context, con):
        calls["squad"] += 1
        return squad_answer()

    monkeypatch.setattr(live, "connect", lambda settings: nullcontext())
    monkeypatch.setattr(live, "connect_path", lambda path, read_only: nullcontext())
    monkeypatch.setattr(live, "ensure_history", lambda settings, con, gws: None)
    monkeypatch.setattr(live, "load_odds", lambda settings, con, season: None)
    monkeypatch.setattr(live, "update_current", update_current)
    monkeypatch.setattr(live, "current_team", current_team)
    monkeypatch.setattr(live, "get_my_team", get_my_team)
    return calls


@pytest.fixture
def teams(calls, tmp_path):
    return LiveTeams(Settings(entry_id=None, data_dir=tmp_path))


def test_a_second_request_uses_the_saved_answer(teams, calls):
    first = teams.answer(1, "squad")
    second = teams.answer(1, "squad")

    assert first == second
    assert (calls["refresh"], calls["team"], calls["squad"]) == (1, 1, 1)


def test_old_data_is_loaded_again(teams, calls):
    teams.answer(1, "squad")
    teams._data.created_at -= live.REFRESH_AFTER + timedelta(seconds=1)
    teams.answer(1, "squad")

    assert (calls["refresh"], calls["team"], calls["squad"]) == (2, 2, 2)


def test_no_answer_between_the_deadline_and_the_last_match(teams, calls):
    calls["deadline"] = datetime.now(UTC) - timedelta(minutes=1)

    with pytest.raises(LiveError, match="GW18 deadline has passed"):
        teams.answer(1, "squad")


def test_the_number_of_new_teams_is_limited(teams, monkeypatch):
    monkeypatch.setattr(live, "MAX_TEAMS_PER_REFRESH", 1)
    teams.answer(1, "squad")

    with pytest.raises(LiveError, match="Too many teams"):
        teams.answer(2, "squad")
    assert teams.answer(1, "squad")


def test_a_busy_server_does_not_wait_forever(teams, monkeypatch):
    monkeypatch.setattr(live, "MAX_WAIT_S", 0.01)

    with teams._lock, pytest.raises(LiveError, match="Try again in a minute"):
        teams.answer(1, "squad")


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
        teams.answer(1, "squad")


def test_another_http_error_is_not_hidden(teams, monkeypatch):
    def current_team(con, client, entry_id):
        raise http_error(403)

    monkeypatch.setattr(live, "current_team", current_team)

    with pytest.raises(httpx.HTTPStatusError):
        teams.answer(1, "squad")


@pytest.fixture
def models(teams, calls, monkeypatch, tmp_path):
    asked = []

    def ask(settings, model, options, goal):
        asked.append(model)
        if model == "glm-5.4":
            raise AdviserError("no JSON")
        return options.plans[1]

    con = duckdb.connect()
    monkeypatch.setattr(live, "connect", lambda settings: nullcontext(con))
    monkeypatch.setattr(live, "connect_path", lambda path, read_only: nullcontext(con))
    monkeypatch.setattr(live, "build_options", lambda context, con: gameweek_options())
    monkeypatch.setattr(live, "ask", ask)
    teams._settings = Settings(entry_id=None, data_dir=tmp_path, llm_api_key="key", ask_passcode="right")
    return asked


def test_each_model_chooses_once_a_day_for_a_team(teams, models):
    assert teams.ask_models(1, "right", "season") == ["GLM 5.4"]
    assert teams.ask_models(1, "right", "season") == ["GLM 5.4"]

    assert Counter(models) == {"kimi-k3.1-pro": 1, "deepseek-v4.1-flash:1214": 1, "glm-5.4": 2}


def test_each_goal_has_its_own_choice(teams, models):
    teams.ask_models(1, "right", "season")
    teams.ask_models(1, "right", "week")

    assert Counter(models)["kimi-k3.1-pro"] == 2


def test_a_wrong_passcode_reaches_no_model(teams, models):
    for passcode in ("", "wrong", "r\u00e9"):
        with pytest.raises(LiveError, match="passcode is not correct"):
            teams.ask_models(1, passcode, "season")
    assert models == []


@pytest.mark.parametrize("settings", [{"llm_api_key": "key"}, {"ask_passcode": "right"}])
def test_the_models_are_off_without_the_key_or_the_passcode(teams, models, tmp_path, settings):
    teams._settings = Settings(entry_id=None, data_dir=tmp_path, **settings)

    assert not teams.may_ask("")
    assert not teams.may_ask("right")


def test_the_model_answers_have_a_daily_limit(teams, models, monkeypatch):
    monkeypatch.setattr(live, "MAX_MODEL_ANSWERS_PER_DAY", 4)
    teams.ask_models(1, "right", "season")

    with pytest.raises(LiveError, match="enough questions for today"):
        teams.ask_models(2, "right", "season")
    assert len(models) == 3
