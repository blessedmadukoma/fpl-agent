"""Serve the pages from the committed exports."""

import hmac

import pytest
from fastapi.testclient import TestClient
from fixtures.web.pages import live_choices, team_view
from prometheus_client import REGISTRY

from fpl.fplapi import FplUnavailable
from fpl.live import LiveError
from fpl.web import app as web
from fpl.web.app import app

client = TestClient(app)


def test_answer_page_shows_the_case():
    response = client.get("/answers/step19e-glm-5-3-cloud-t0-r1/ambiguous-player-name")

    assert response.status_code == 200
    assert "Asked during eval run step19e-glm-5-3-cloud-t0-r1" in response.text
    assert response.headers["content-security-policy"].startswith("default-src 'self'")


def test_unknown_answer_is_not_found():
    assert client.get("/answers/step19e-glm-5-3-cloud-t0-r1/no-such-case").status_code == 404


def test_evals_page_adds_up_the_runs():
    app.state.live = FakeLive()

    response = client.get("/evals")

    assert response.text.count('<tbody class="group">') == 42
    assert "3 runs of 20 cases" in response.text


def test_evals_compare_the_models_on_one_version_of_the_agent():
    scores = web.compare_models()

    assert {score.row.commit for score in scores} == {"5642741"}
    assert [score.name for score in scores][:2] == ["GLM 5.3", "GPT-OSS 120B"]
    assert (scores[0].row.answer_checks.passed, scores[0].row.answer_checks.total) == (60, 60)


def test_live_scores_use_finished_gameweeks_for_the_points():
    [projection, glm] = web.live_scores(live_choices(), "week")
    [waiting] = web.live_scores(live_choices(), "season")

    assert (projection.name, projection.actual, projection.against_projection) == ("Projection model", 58, 0)
    assert (glm.name, glm.actual, glm.against_projection) == ("GLM 5.4", 51, -7)
    assert (waiting.choices, waiting.finished, waiting.actual) == (1, 0, None)


def test_history_shows_the_live_choices_without_the_team():
    app.state.live = FakeLive()

    response = client.get("/history")

    assert "Sell Player 12, buy Player 16, captain Player 13" in response.text
    assert "Example FC" not in response.text


def test_history_filters_the_cases():
    response = client.get("/history/tests", params={"status": "error"})

    assert "35 questions" in response.text


def test_history_returns_only_the_results_to_htmx():
    response = client.get("/history/tests", params={"q": "captain"}, headers={"HX-Request": "true"})

    assert "182 questions" in response.text
    assert "<html" not in response.text


def test_pages_answer_head_requests_with_the_security_headers():
    response = client.head("/history/tests")

    assert response.status_code == 200
    assert response.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    assert response.headers["content-security-policy"].startswith("default-src 'self'")


def test_health_check():
    assert client.get("/healthz").text == "ok"


class FakeLive:
    def __init__(self, error=None, ready=False):
        self.error = error
        self.ready = ready
        self.calls = []
        self.choices = live_choices()

    def ready_view(self, entry_id):
        self.calls.append(("ready", entry_id))
        return team_view() if self.ready else None

    def view(self, entry_id):
        self.calls.append(("view", entry_id))
        if self.error is not None:
            raise self.error
        return team_view()

    def may_ask(self, passcode):
        return passcode == "right"

    def ask_models(self, entry_id, passcode, goal):
        if not self.may_ask(passcode):
            raise LiveError("This passcode is not correct.")
        self.calls.append(("ask", goal))
        return []


@pytest.fixture
def deploy_request(monkeypatch, tmp_path):
    monkeypatch.setenv("DEPLOY_WEBHOOK_SECRET", "test-secret")
    monkeypatch.setattr(web, "DEPLOY_REQUEST", tmp_path / "deploy-requested")
    return web.DEPLOY_REQUEST


def signed(body, secret="test-secret"):
    return {"X-Hub-Signature-256": f"sha256={hmac.digest(secret.encode(), body, 'sha256').hex()}"}


def test_a_signed_webhook_requests_a_deploy(deploy_request):
    response = client.post("/deploy", content=b"{}", headers=signed(b"{}"))

    assert response.status_code == 202
    assert deploy_request.exists()


@pytest.mark.parametrize("headers", [
    {},
    signed(b"{}", secret="other-secret"),
    signed(b"another body"),
    {"X-Hub-Signature-256": "sha256=\u00e9".encode("latin-1")},
])
def test_other_requests_cannot_deploy(deploy_request, headers):
    response = client.post("/deploy", content=b"{}", headers=headers)

    assert response.status_code == 403
    assert not deploy_request.exists()


def test_a_very_large_webhook_is_refused(deploy_request):
    body = b"x" * (web.MAX_WEBHOOK_BYTES + 1)

    assert client.post("/deploy", content=body, headers=signed(body)).status_code == 413
    assert not deploy_request.exists()


def test_deploys_are_off_without_a_secret(deploy_request, monkeypatch):
    monkeypatch.delenv("DEPLOY_WEBHOOK_SECRET")

    assert client.post("/deploy", content=b"{}", headers=signed(b"{}", secret="")).status_code == 503
    assert not deploy_request.exists()


def test_the_bare_address_opens_the_team_page():
    response = client.get("/", follow_redirects=False)

    assert response.headers["location"] == "/team"


def test_team_page_starts_empty():
    app.state.live = FakeLive()

    response = client.get("/team")

    assert "What should you do this gameweek?" in response.text
    assert app.state.live.calls == []


@pytest.mark.parametrize("team_id", [
    "1234567",
    " 1234567 ",
    "https://fantasy.premierleague.com/entry/1234567/event/17",
    "fantasy.premierleague.com/en/entry/1234567/history",
])
def test_team_page_accepts_a_number_or_a_link(team_id):
    app.state.live = FakeLive(ready=True)

    response = client.get("/team", params={"id": team_id})

    assert "Example FC" in response.text
    assert app.state.live.calls == [("ready", 1234567)]


@pytest.mark.parametrize("path", ["/team", "/team/view"])
@pytest.mark.parametrize("team_id", ["abc", "12345678901", "-5", "1 or 2", "<script>alert(1)</script>"])
def test_team_page_refuses_other_text(path, team_id):
    app.state.live = FakeLive()

    response = client.get(path, params={"id": team_id})

    assert "Enter the number of your team" in response.text
    assert "<script>alert" not in response.text
    assert app.state.live.calls == []


def test_a_new_team_sees_a_message_while_the_page_calculates():
    app.state.live = FakeLive()

    response = client.get("/team", params={"id": "7", "goal": "week"})

    assert "Reading team 7" in response.text
    assert 'hx-get="/team/view?id=7&amp;goal=week"' in response.text
    assert app.state.live.calls == [("ready", 7)]


def test_the_calculated_view_is_only_a_part_of_the_page():
    app.state.live = FakeLive()

    response = client.get("/team/view", params={"id": "7"})

    assert "Example FC" in response.text
    assert "<html" not in response.text


def test_no_get_request_can_ask_a_model():
    app.state.live = FakeLive(ready=True)

    for goal in ("season", "week"):
        client.get("/team", params={"id": "1", "goal": goal})
        client.get("/team/view", params={"id": "1", "goal": goal})

    assert "ask" not in {name for name, _ in app.state.live.calls}


def count_answers(result):
    return REGISTRY.get_sample_value("fpl_team_answer_seconds_count", {"action": "open", "result": result}) or 0


@pytest.mark.parametrize("error, message, result", [
    (LiveError("Too many new teams."), "Too many new teams.", "refused"),
    (FplUnavailable("secret path"), "FPL does not answer at the moment", "fpl_down"),
])
def test_team_page_explains_and_counts_a_failure(error, message, result):
    app.state.live = FakeLive(error)
    before = count_answers(result)

    response = client.get("/team/view", params={"id": "1"})

    assert count_answers(result) == before + 1
    assert response.status_code == 200
    assert message in response.text
    assert "secret path" not in response.text


def ask(passcode, goal="season", **cookies):
    app.state.live = FakeLive()
    visitor = TestClient(app, base_url="https://testserver", cookies=cookies)
    body = f"passcode={passcode}" if passcode is not None else ""
    return visitor.post(f"/team/models?id=1&goal={goal}", content=body)


def test_the_right_passcode_asks_the_models_and_is_kept_in_a_private_cookie():
    response = ask("right")

    assert app.state.live.calls == [("ask", "season"), ("view", 1)]
    assert "HttpOnly" in response.headers["set-cookie"]
    assert "Secure" in response.headers["set-cookie"]
    assert "SameSite=strict" in response.headers["set-cookie"]


@pytest.mark.parametrize("passcode", ["wrong", "", None])
def test_no_model_is_asked_without_the_passcode(passcode):
    response = ask(passcode)

    assert app.state.live.calls == [("view", 1)]
    assert "This passcode is not correct." in response.text
    assert "set-cookie" not in response.headers


def test_the_models_are_asked_for_the_goal_in_view():
    ask("right", goal="week")

    assert app.state.live.calls[0] == ("ask", "week")


def test_another_goal_is_refused():
    assert ask("right", goal="ignore").status_code == 422
    assert app.state.live.calls == []


def test_a_known_visitor_does_not_enter_the_passcode_again():
    ask(None, ask_passcode="right")

    assert app.state.live.calls == [("ask", "season"), ("view", 1)]


def test_a_link_cannot_ask_the_models():
    app.state.live = FakeLive()

    assert client.get("/team/models", params={"id": "1"}).status_code == 405
    assert app.state.live.calls == []


def test_a_very_large_form_is_refused():
    assert ask("x" * 2000).status_code == 413
