"""Serve the pages from the committed exports."""

import hmac

import pytest
from fastapi.testclient import TestClient
from fixtures.web.pages import squad_answer, team_state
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
    response = client.get("/evals")

    assert "step19e-glm-5-3-cloud-t0-r1 · glm-5.3:cloud" in response.text
    assert "USD 0.0099 per case" in response.text
    assert response.text.count('<tbody class="group">') == 42
    assert "3 runs of 20 cases" in response.text


def test_history_filters_the_cases():
    response = client.get("/history", params={"status": "error"})

    assert "35 questions" in response.text


def test_history_returns_only_the_results_to_htmx():
    response = client.get("/history", params={"q": "captain"}, headers={"HX-Request": "true"})

    assert "182 questions" in response.text
    assert "<html" not in response.text


def test_pages_answer_head_requests_with_the_security_headers():
    response = client.head("/evals")

    assert response.status_code == 200
    assert response.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    assert response.headers["content-security-policy"].startswith("default-src 'self'")


def test_health_check():
    assert client.get("/healthz").text == "ok"


class FakeLive:
    def __init__(self, error=None):
        self.error = error
        self.asked = []

    def answer(self, entry_id, box):
        self.asked.append((entry_id, box))
        if self.error is not None:
            raise self.error
        return team_state(), squad_answer()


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

    assert "Show my team" in response.text
    assert app.state.live.asked == []


@pytest.mark.parametrize("team_id", [
    "1234567",
    " 1234567 ",
    "https://fantasy.premierleague.com/entry/1234567/event/17",
    "fantasy.premierleague.com/en/entry/1234567/history",
])
def test_team_page_accepts_a_number_or_a_link(team_id):
    app.state.live = FakeLive()

    response = client.get("/team", params={"id": team_id})

    assert "Example FC" in response.text
    assert app.state.live.asked == [(1234567, "squad")]


@pytest.mark.parametrize("team_id", ["abc", "12345678901", "-5", "1 or 2", "<script>alert(1)</script>"])
def test_team_page_refuses_other_text(team_id):
    app.state.live = FakeLive()

    response = client.get("/team", params={"id": team_id})

    assert "Enter the number of your team" in response.text
    assert "<script>alert" not in response.text
    assert app.state.live.asked == []


def count_answers(result):
    return REGISTRY.get_sample_value("fpl_team_answer_seconds_count", {"box": "squad", "result": result}) or 0


@pytest.mark.parametrize("error, message, result", [
    (LiveError("The GW18 deadline has passed."), "The GW18 deadline has passed.", "refused"),
    (FplUnavailable("secret path"), "FPL does not answer at the moment", "fpl_down"),
])
def test_team_page_explains_and_counts_a_failure(error, message, result):
    app.state.live = FakeLive(error)
    before = count_answers(result)

    response = client.get("/team", params={"id": "1"})

    assert count_answers(result) == before + 1

    assert response.status_code == 200
    assert message in response.text
    assert "secret path" not in response.text


def test_team_page_returns_only_the_result_to_htmx():
    app.state.live = FakeLive()

    response = client.get("/team", params={"id": "1"}, headers={"HX-Request": "true"})

    assert "Example FC" in response.text
    assert "<html" not in response.text


def test_team_page_refuses_an_unknown_box():
    assert client.get("/team", params={"id": "1", "box": "wildcard"}).status_code == 422
