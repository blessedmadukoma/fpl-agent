"""A language model may only choose one of the legal plans."""

import json

import httpx
import pytest
from fixtures.web.pages import gameweek_options

from fpl import advisers
from fpl.advisers import AdviserError
from fpl.config import Settings


def answer(**changes):
    return json.dumps({"plan": "B", "captain": "Player 14", "vice_captain": "player 13", "reason": "Form."} | changes)


@pytest.fixture
def reply(monkeypatch, tmp_path):
    sent = {}

    def post(url, **request):
        sent.update(request, url=url)
        return sent["response"]

    def ask(response, goal="season"):
        sent["response"] = response
        settings = Settings(entry_id=None, data_dir=tmp_path, llm_api_key="key", llm_base_url="https://ollama.test/v1/")
        return advisers.ask(settings, "glm-5.4", gameweek_options(), goal), sent

    monkeypatch.setattr(advisers.httpx, "post", post)
    return ask


def response(text, status=200):
    return httpx.Response(status, json={"choices": [{"message": {"content": text}}]},
                          request=httpx.Request("POST", "https://ollama.test"))


def test_the_choice_keeps_the_legal_plan_and_changes_only_the_captain(reply):
    plan, sent = reply(response(f"```json\n{answer()}\n```"))

    legal = gameweek_options().plans[1]
    assert (plan.title, plan.xi, plan.bench) == (legal.title, legal.xi, legal.bench)
    assert (plan.captain, plan.vice_captain, plan.reason) == (14, 13, "Form.")
    assert sent["url"] == "https://ollama.test/v1/chat/completions"


def test_the_question_does_not_show_what_the_projection_model_chose(reply):
    _, sent = reply(response(answer()))

    question = sent["json"]["messages"][0]["content"]
    assert "Triple Captain: expires after GW19. Expected extra points now: 5.5." in question
    assert "Save the valued chips" not in question


def test_the_question_names_the_goal_and_asks_about_the_chips(reply):
    _, season = reply(response(answer()))
    season = season["json"]["messages"][0]["content"]
    _, week = reply(response(answer()), goal="week")
    week = week["json"]["messages"][0]["content"]

    assert "later value of transfers and chips" in season
    assert "most points in GW18. Later gameweeks do not count" in week
    assert "Decide first if a chip must be played now." in season and "Decide first" in week


@pytest.mark.parametrize("text", [
    "I would keep my team.",
    answer(plan="Z"),
    answer(captain="Player 2"),
    answer(captain="Player 13", vice_captain="Player 13"),
    json.dumps({"plan": "A"}),
])
def test_an_unusable_answer_is_an_error(reply, text):
    with pytest.raises(AdviserError):
        reply(response(text))


def test_a_failed_request_is_an_error_without_the_key(reply):
    with pytest.raises(AdviserError) as error:
        reply(response("", status=401))
    assert "key" not in str(error.value)
