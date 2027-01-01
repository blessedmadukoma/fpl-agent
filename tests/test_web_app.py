"""Serve the pages from the committed exports."""

import hmac
from datetime import UTC, datetime
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from fixtures.web.pages import live_choices, team_view
from prometheus_client import REGISTRY

from fpl.decisions import Decision, Decisions
from fpl.fplapi import FplUnavailable
from fpl.live import LiveError
from fpl.visits import Visits
from fpl.web import app as web
from fpl.web.app import app
from fpl.web.templating import VERSION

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

    assert {score["commit"] for score in scores} == {"5642741"}
    assert [score["name"] for score in scores][:2] == ["GLM 5.3", "GPT-OSS 120B"]
    assert scores[0]["answer_checks"] == (60, 60)


def test_live_scores_use_finished_gameweeks_for_the_points():
    [projection, glm] = web.live_scores(live_choices(), "week")
    [waiting] = web.live_scores(live_choices(), "season")

    assert (projection["name"], projection["actual"], projection["against_projection"]) == ("Projection model", 58, 0)
    assert (glm["name"], glm["actual"], glm["against_projection"]) == ("GLM 5.4", 51, -7)
    assert (waiting["choices"], waiting["actual"]) == (1, None)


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
        self.news = {}
        self.news_check = None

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


@pytest.fixture
def site(monkeypatch, tmp_path):
    """The team pages with a stand-in for the calculations."""
    def site(live=None, owner_passcode="", **cookies):
        app.state.live = live or FakeLive()
        app.state.visits = Visits(tmp_path / "visits.sqlite")
        app.state.decisions = Decisions(tmp_path / "decisions.sqlite")
        app.state.owner_passcode = owner_passcode
        return TestClient(app, base_url="https://testserver", cookies=cookies)
    return site


def test_team_page_starts_empty(site):
    response = site().get("/team")

    assert "What should you do this gameweek?" in response.text
    assert app.state.live.calls == []


@pytest.mark.parametrize("team_id", [
    "1234567",
    " 1234567 ",
    "https://fantasy.premierleague.com/en/entry/1234567/event/17",
    "fantasy.premierleague.com/en/entry/1234567/history",
])
def test_a_number_or_a_link_leads_to_the_address_of_the_team(site, team_id):
    response = site(FakeLive(ready=True)).get("/team", params={"id": team_id})

    assert response.url.path == "/team/1234567" and not response.url.query
    assert "Example FC" in response.text
    assert app.state.live.calls == [("ready", 1234567)]


@pytest.mark.parametrize("team_id, message", [
    ("79762dc6f9e7", "79762dc6f9e7 is not a team number"),
    ("12345678901", "Enter the number of your team"),
    ("1 or 2", "Enter the number of your team"),
    ("<script>alert(1)</script>", "Enter the number of your team"),
])
def test_team_page_explains_what_it_needs(site, team_id, message):
    response = site().get("/team", params={"id": team_id})

    assert message in response.text
    assert "<script>alert" not in response.text
    assert app.state.live.calls == []


def test_the_browser_remembers_the_last_team(site):
    visitor = site(FakeLive(ready=True))
    visitor.get("/team/7")

    assert visitor.get("/team", follow_redirects=False).headers["location"] == "/team/7"


def test_the_start_page_never_leads_to_the_last_team_by_itself(site):
    visitor = site(FakeLive(ready=True))
    visitor.get("/team/7")

    response = visitor.get("/", follow_redirects=False)

    assert response.status_code == 200 and "What should you do this gameweek?" in response.text


@pytest.mark.parametrize("path", ["/team/0", "/team/abc", "/team/123456789", "/team/7?goal=ignore"])
def test_other_addresses_are_refused(site, path):
    assert site().get(path).status_code == 422
    assert app.state.live.calls == []


def test_a_new_team_sees_a_message_while_the_page_calculates(site):
    response = site().get("/team/7?goal=week")

    assert "Reading team 7" in response.text
    assert 'hx-get="/team/7/view?goal=week"' in response.text
    assert app.state.live.calls == [("ready", 7)]


def test_the_calculated_view_is_only_a_part_of_the_page(site):
    response = site().get("/team/7/view")

    assert "Example FC" in response.text
    assert "<html" not in response.text


def test_a_link_inside_the_site_loads_the_whole_page(site):
    response = site().get("/history/tests", headers={"HX-Request": "true", "HX-Boosted": "true", "X-Version": VERSION})

    assert "<html" in response.text


def test_no_get_request_can_ask_a_model(site):
    visitor = site(FakeLive(ready=True))
    for goal in ("season", "week"):
        visitor.get(f"/team/1?goal={goal}")
        visitor.get(f"/team/1/view?goal={goal}")

    assert "ask" not in {name for name, _ in app.state.live.calls}
    assert visitor.get("/team/1/models").status_code == 405


def test_only_the_owner_sees_who_used_the_page(site):
    visitor = site(FakeLive(ready=True), owner_passcode="mine")
    visitor.get("/team/1")

    assert "Example FC" not in visitor.get("/teams").text
    assert "This passcode is not correct." in visitor.post("/teams", content="passcode=other").text
    response = visitor.post("/teams", content="passcode=mine")
    assert "Example FC" in response.text and "Sell Player 12, buy Player 16" in response.text
    assert response.headers["cache-control"] == "no-store" and "set-cookie" not in response.headers


def test_the_owner_enters_the_passcode_on_every_visit(site):
    owner = site(FakeLive(ready=True), owner_passcode="mine")
    owner.get("/team/1")
    owner.post("/teams", content="passcode=mine")

    page = owner.get("/teams").text
    assert "Owner passcode" in page and "Example FC" not in page


def test_the_owner_page_does_not_exist_without_a_passcode(site):
    assert site().get("/teams").status_code == 404
    assert site().post("/teams", content="passcode=").status_code == 404


def count_answers(result):
    return REGISTRY.get_sample_value("fpl_team_answer_seconds_count", {"action": "open", "result": result}) or 0


@pytest.mark.parametrize("error, message, result", [
    (LiveError("Too many new teams."), "Too many new teams.", "refused"),
    (FplUnavailable("secret path"), "FPL does not answer at the moment", "fpl_down"),
])
def test_team_page_explains_and_counts_a_failure(site, error, message, result):
    before = count_answers(result)

    response = site(FakeLive(error)).get("/team/1/view")

    assert count_answers(result) == before + 1
    assert response.status_code == 200
    assert message in response.text
    assert "secret path" not in response.text


@pytest.fixture
def ask(site):
    def ask(passcode, goal="season", **cookies):
        return site(**cookies).post(f"/team/1/models?goal={goal}", content=f"passcode={passcode}" if passcode is not None else "")
    return ask


def test_the_right_passcode_asks_the_models_and_is_kept_in_a_private_cookie(ask):
    response = ask("right", goal="week")

    assert app.state.live.calls == [("ask", "week"), ("view", 1)]
    cookie = next(value for value in response.headers.get_list("set-cookie") if value.startswith("ask_passcode"))
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=strict" in cookie


@pytest.mark.parametrize("passcode", ["wrong", "", None])
def test_no_model_is_asked_without_the_passcode(ask, passcode):
    response = ask(passcode)

    assert app.state.live.calls == [("view", 1)]
    assert "This passcode is not correct." in response.text
    assert "ask_passcode" not in str(response.headers)
    assert app.state.visits.teams()[0].questions == 0


def test_another_goal_is_refused(ask):
    assert ask("right", goal="ignore").status_code == 422
    assert app.state.live.calls == []


def test_a_known_visitor_does_not_enter_the_passcode_again(ask):
    ask(None, ask_passcode="right")

    assert app.state.live.calls == [("ask", "season"), ("view", 1)]


def test_a_very_large_form_is_refused(ask):
    assert ask("x" * web.MAX_FORM_BYTES).status_code == 413


@pytest.mark.parametrize("headers", [{}, {"X-Version": "old"}])
def test_a_tab_from_before_a_release_loads_the_whole_page(headers):
    response = client.get("/history/tests?page=2", headers={"HX-Boosted": "true", **headers})

    assert response.headers["HX-Redirect"] == "/history/tests?page=2"
    assert response.text == ""


def test_a_tab_with_the_current_version_swaps_the_content():
    response = client.get("/history/tests", headers={"HX-Boosted": "true", "HX-Request": "true", "X-Version": VERSION})

    assert "HX-Redirect" not in response.headers
    assert f"app.css?v={VERSION}" in response.text


def decide(visitor, **fields):
    form = {"plan": "Player 12 to Player 16", "captain": "Player 14", "target": "65", "reason": "He starts"} | fields
    return visitor.post("/team/1/decision?goal=week", content=urlencode(form), headers={"HX-Request": "true"})


def test_a_decision_is_kept_for_the_browser_that_saved_it(site):
    visitor = site(FakeLive(ready=True))
    response = decide(visitor)
    rival = site(FakeLive(ready=True))

    assert "Your decision for GW18" in response.text and "<html" not in response.text
    assert "Player 12 to Player 16" in visitor.get("/team/1").text
    assert "Your decision for GW18" not in rival.get("/team/1").text
    cookie = next(value for value in response.headers.get_list("set-cookie") if value.startswith("browser"))
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie


def test_a_new_decision_replaces_the_old_one(site):
    visitor = site()
    decide(visitor)
    decide(visitor, captain="Player 13", target="", reason="")

    assert app.state.decisions.by_gameweek(visitor.cookies["browser"], 1) == {
        18: Decision("Player 12 to Player 16", "Player 13", None, "")}


@pytest.mark.parametrize("deadline, fields, message", [
    (datetime(2026, 1, 1, tzinfo=UTC), {}, "The GW18 deadline has passed"),
    (None, {"captain": " "}, "Enter what you will do and your captain."),
])
def test_a_late_or_empty_decision_is_not_saved(site, deadline, fields, message):
    live = FakeLive()
    live.view = lambda entry_id: team_view(deadline=deadline)
    visitor = site(live)

    assert message in decide(visitor, **fields).text
    assert "browser" not in visitor.cookies


def test_another_website_cannot_save_a_decision(site):
    response = site().post("/team/1/decision", content="plan=x&captain=y", headers={"Sec-Fetch-Site": "cross-site"})

    assert response.status_code == 403 and "set-cookie" not in response.headers
