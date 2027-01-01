"""Render each page template with example data."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from fixtures.web.pages import (
    answer_page, finished_view, gameweek_plan, live_choices, move, saved_week, team_page, team_view,
)

from fpl.decisions import Decision
from fpl.live import OwnResult
from fpl.news import PlayerNews
from fpl.plans import SavedPlan
from fpl.web.app import evals_page, questions_page
from fpl.web.templating import templates


def render(name, page):
    return templates.env.get_template(name).render(page=page)


def test_evals_page_shows_the_latest_run_and_the_groups():
    html = render("evals.html", evals_page(live_choices()))

    assert "18 / 20" in html
    assert "100% <span" in html
    assert "-7.0" in html and "waiting" in html
    assert "3 runs of 20 cases" in html
    assert "step19d-glm-5-3-cloud-t0-r3" in html
    assert "not reviewed" in html and "not scored" in html
    assert 'href="/answers/step19e-glm-5-3-cloud-t0-r1/ambiguous-player-name"' in html


def test_history_fragment_holds_only_the_results():
    full = render("tests.html", questions_page())
    fragment = render("tests_results.html", questions_page())

    assert full.count('id="history-count"') == 1
    assert "<html" not in fragment
    assert 'hx-swap-oob="true"' in fragment
    assert 'href="/history/tests?page=2"' in fragment


def test_answer_page_renders_markdown_and_escapes_html():
    page = answer_page()
    page["case"].answer = "**Bold** <script>alert(1)</script>"
    page["case"].question = "<b>Question</b>"

    html = render("answer.html", page)

    assert "<strong>Bold</strong>" in html
    assert "<script>alert" not in html
    assert "&lt;b&gt;Question" in html


def test_answer_page_shows_a_failed_run():
    html = render("answer.html", answer_page("step19-gpt-oss-120b-cloud-t0-r1", "player-history"))

    assert "No answer. The run stopped with ValidationError." in html


def test_team_page_starts_with_the_answer():
    html = render("team.html", team_page())

    assert "Make no transfer, captain Player 13" in html
    assert "Save the valued chips this GW." in html
    assert html.index("Make no transfer, captain") < html.index("Your squad")


@pytest.mark.parametrize("plan, answer", [
    (gameweek_plan(chip="freehit"), "Play your Free Hit, captain Player 13"),
    (gameweek_plan(chip="3xc", buys=["Player 16"]), "Play your Triple Captain and make 1 transfer, captain Player 13"),
    (gameweek_plan(buys=["Player 16"]), "Sell Player 12, buy Player 16, captain Player 13"),
    (gameweek_plan(buys=["Player 16", "Player 17"]), "Make 2 transfers, captain Player 13"),
])
def test_the_answer_names_the_chip_or_the_transfers(plan, answer):
    html = render("team_view.html", team_page(team_view([saved_week(plans=[SavedPlan("Projection model", plan)])])))

    assert answer in html


def test_only_the_chosen_goal_is_visible_at_first():
    html = render("team_view.html", team_page(goal="week"))

    assert 'data-goal="season" hidden' in html
    assert 'data-goal="week">' in html


def test_the_recommended_plan_is_open_at_first_although_another_has_more_points():
    plans = [SavedPlan("Projection model", gameweek_plan()), SavedPlan("", gameweek_plan("Free Hit", chip="freehit", points=9.0))]
    html = render("team_view.html", team_page(team_view([saved_week(plans=plans)])))
    season = html[html.index('data-goal="season"'):html.index('data-goal="week"')]

    assert season.index("Free Hit") < season.index("No transfer")
    assert 'data-show="season-2" aria-pressed="true"' in season and 'data-panel="season-1" hidden' in season
    assert season.count("Recommended.") == 1


def test_a_transfer_shows_the_matches_and_the_reason():
    plan = gameweek_plan(buys=["Player 16"]).model_copy(update={"moves": [move()]})
    html = render("team_view.html", team_page(team_view([saved_week(plans=[SavedPlan("Projection model", plan)])])))

    assert "Player 16 is expected to score 6.0 more points." in html
    assert "LIV (A)" in html and "SUN (H)" in html
    assert "<strong>10.0</strong>" in html


def test_a_manager_quote_shows_its_source():
    quote = PlayerNews(element_id=3, claim="ruled_out", speaker="A Manager", quote="<b>He is out.</b>",
                       url="https://example.com/team-news", published_at=datetime.now(UTC))
    html = render("team_view.html", team_page(news={3: [quote], 99: [quote]}))

    assert "Ruled out" in html and "A Manager" in html
    assert html.count("&lt;b&gt;He is out.&lt;/b&gt;") == 1
    assert 'href="https://example.com/team-news"' in html and ">example.com</a>" in html


def test_the_page_tells_a_search_without_a_result_from_no_search():
    searched = render("team_view.html", team_page(news_check=(14, datetime.now(UTC))))

    assert "14 of 20 clubs" in searched and "No usable quote about these players yet." in searched
    assert "of 20 clubs" not in render("team_view.html", team_page())


def test_team_page_shows_the_squad_and_the_injury_news():
    html = render("team_view.html", team_page())

    assert "£1.5m" in html
    assert "Knee injury - 75% chance of playing" in html
    assert "+5.5 now" in html and "Expires after GW19." in html


def test_the_page_after_the_deadline():
    past = datetime.now(UTC) - timedelta(minutes=1)
    locked = render("team_view.html", team_page(team_view(deadline=past)))
    new_team = render("team_view.html", team_page(team_view([], deadline=past)))

    assert "This is the plan before the deadline." in locked and "Ask the AI models" not in locked
    assert "GW18 has started, so its plans are closed." in new_team


@pytest.mark.parametrize("name, page", [
    ("team.html", team_page()),
    ("evals.html", evals_page(live_choices())),
    ("history.html", {"choices": live_choices()}),
    ("tests.html", questions_page()),
    ("answer.html", answer_page()),
])
def test_pages_need_no_inline_script_or_style(name, page):
    html = render(name, page)

    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert " style=" not in html


def table_rows(html):
    table = html[html.index('class="real-points"'):html.index("</table>", html.index('class="real-points"'))]
    return [[re.sub(r"<[^>]+>", "", cell).strip() for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row)]
            for row in table.split("<tr>")[2:]]


def test_a_finished_gameweek_compares_what_was_done_with_what_was_recommended():
    assert table_rows(render("team_view.html", team_page(finished_view()))) == [
        ["You", "Played Triple Captain, captain Player 13", "", "", "60"],
        ["Projection model", "Make no transfer, captain Player 13", "10 of 11", "48.0", "58"],
        ["Kimi K3.1 Pro", "Play your Triple Captain, captain Player 13", "10 of 11", "52.0", "61"]]


def test_the_comparison_waits_for_the_real_points():
    own = OwnResult(12, "Player 14", None, 2, list(range(1, 12)))
    html = render("team_view.html", team_page(team_view(own_results={18: own}, deadline=datetime.now(UTC) - timedelta(minutes=1))))

    assert table_rows(html)[0] == ["You", "Made 2 transfers, captain Player 14", "", "", "after GW18"]


def test_a_known_visitor_sees_no_passcode_field():
    assert 'type="password"' in render("team_view.html", team_page())

    html = render("team_view.html", team_page(knows_passcode=True))

    assert "Ask 1 model" in html and 'type="password"' not in html


def test_the_models_can_be_asked_before_the_plan_in_detail():
    html = render("team_view.html", team_page())

    assert html.index('aria-label="Plans"') < html.index("Ask the AI models") < html.index('class="decision"')


def test_the_reasons_of_several_models_are_folded_below_the_transfers():
    plan = gameweek_plan(buys=["Player 16"]).model_copy(update={"moves": [move()], "reason": "It scores the most."})
    week = saved_week(plans=[SavedPlan("Projection model", plan), SavedPlan("Kimi K3.1 Pro", plan)])
    html = render("team_view.html", team_page(team_view([week])))

    assert html.index("+6.0") < html.index("<summary>Why 2 models chose this plan</summary>") < html.index("It scores the most.")
    assert "<strong>Projection model:</strong> It scores the most." in html


def test_models_with_the_same_plan_share_a_row_in_the_comparison():
    own = OwnResult(12, "Player 14", None, 2, list(range(1, 12)))
    week = saved_week(plans=[SavedPlan("Projection model", gameweek_plan()), SavedPlan("Kimi K3.1 Pro", gameweek_plan())])
    html = render("team_view.html", team_page(team_view([week], own_results={18: own})))

    assert [row[0] for row in table_rows(html)] == ["You", "Projection model, Kimi K3.1 Pro"]


@pytest.mark.parametrize("plan, text", [
    (gameweek_plan(), "No transfer"),
    (gameweek_plan(chip="freehit", buys=["Player 16"]).model_copy(update={"moves": [move()]}), "Free Hit"),
    (gameweek_plan(chip="3xc", buys=["Player 16"]).model_copy(update={"moves": [move()]}), "Triple Captain: Player 12 to Player 16"),
])
def test_the_decision_form_starts_with_the_plan_on_the_page(plan, text):
    html = render("team_view.html", team_page(team_view([saved_week(plans=[SavedPlan("Projection model", plan)])])))

    assert f'name="plan" maxlength="200" required value="{text}"' in html
    assert 'name="captain" maxlength="40" required value="Player 13"' in html


def test_a_decision_stays_visible_after_the_deadline_without_the_form():
    decided = {18: Decision("No transfer", "Player 13", 65, "<b>Safe</b>")}
    html = render("team_view.html", team_page(team_view(deadline=datetime.now(UTC) - timedelta(minutes=1)), decisions=decided))

    assert "Your decision for GW18" in html and "&lt;b&gt;Safe" in html
    assert 'name="plan"' not in html


def test_the_comparison_keeps_the_real_team_beside_the_saved_decision():
    decided = {17: Decision("No transfer", "Player 14", 65, "Home match")}
    you, saved = table_rows(render("team_view.html", team_page(finished_view(), decisions=decided)))[:2]

    assert you == ["You", "Played Triple Captain, captain Player 13", "", "", "60"]
    assert saved == ["Your saved decision", "No transfer, captain Player 14Home match", "", "65 target", ""]


def test_the_line_up_is_a_pitch_and_a_list():
    html = render("team_view.html", team_page(team_view([saved_week(plans=[SavedPlan("Projection model", gameweek_plan())])])))
    season = html[html.index('data-goal="season"'):html.index('data-goal="week"')]

    assert season.count('class="shirt-name"') == 15
    assert season.count("LEE (A)") == 2 * 15 + len(["captain", "vice-captain"])
    assert "Player 13 (C)" in season and "Player 14 (V)" in season


def test_history_links_every_choice_to_its_goal():
    html = render("history.html", {"choices": live_choices()})

    assert "for the season" in html and "for GW17 only" in html
    assert "<strong>58</strong>" in html and "after GW18" in html
