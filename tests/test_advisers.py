"""A language model may only choose one of the legal plans."""

import json

import httpx
import pytest
from fixtures.web.pages import gameweek_options

from fpl import advisers
from fpl.advisers import AdviserError, Quote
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
        return advisers.ask(settings, "glm-5.4", gameweek_options(), goal, []), sent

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


QUOTE = Quote(speaker="A Manager", player="Player 13", day="4 January", text="Player 13 is tired.")
BECAUSE = "Manager rests him."


@pytest.fixture
def ask_with_quote(monkeypatch, tmp_path):
    """Answer the question without quotes and the question with quotes."""
    def ask(without, with_quote, options=None):
        def post(url, json, **request):
            return with_quote if '- A Manager about Player 13, 4 January: "Player 13 is tired."' in json["messages"][0]["content"] else without

        monkeypatch.setattr(advisers.httpx, "post", post)
        settings = Settings(entry_id=None, data_dir=tmp_path, llm_api_key="key", llm_base_url="https://ollama.test/v1/")
        return advisers.ask(settings, "glm-5.4", options or gameweek_options(), "season", [QUOTE])
    return ask


def test_a_quote_can_change_a_close_choice_and_the_reason_says_so(ask_with_quote):
    plan = ask_with_quote(response(answer(captain="Player 13", vice_captain="Player 14")), response(answer(reason=BECAUSE)))

    assert plan.captain == 14
    assert plan.reason == "Manager rests him. Without the manager quotes: 1 transfer, captain Player 13."


def test_a_quote_cannot_cost_many_points(ask_with_quote):
    """Plan B has 54 points and plan A has 48, so the answer without quotes stays."""
    plan = ask_with_quote(response(answer()), response(answer(plan="A", reason=BECAUSE)))

    assert (plan.title, plan.reason) == ("1 transfer", "Form.")


def test_a_quote_cannot_cost_later_points(ask_with_quote):
    options = gameweek_options()
    options.plans[1].horizon_gain = 3.0
    options.plans[0].xi = options.plans[1].xi

    assert ask_with_quote(response(answer()), response(answer(plan="A", reason=BECAUSE)), options).title == "1 transfer"


def test_a_quote_cannot_change_a_chip(ask_with_quote):
    options = gameweek_options()
    options.plans[2].xi = options.plans[1].xi

    assert ask_with_quote(response(answer()), response(answer(plan="C", reason=BECAUSE)), options).chip is None


def test_the_first_choice_stays_when_the_second_answer_is_unusable(ask_with_quote):
    assert ask_with_quote(response(answer()), response("", status=500)).title == "1 transfer"


def test_a_change_without_a_manager_in_the_reason_does_not_count(ask_with_quote):
    plan = ask_with_quote(response(answer(captain="Player 13", vice_captain="Player 14")), response(answer(reason="More form.")))

    assert (plan.captain, plan.reason) == (13, "Form.")
