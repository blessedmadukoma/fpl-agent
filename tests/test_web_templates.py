"""Render each page template with example data."""

import re

import pytest
from fixtures.web.pages import (
    answer_page, chips_answer, evals_page, gameweek_plan, history_page, plans_answer, team_page, transfers_answer,
)

from fpl.live import OwnResult
from fpl.plans import SavedGameweek, SavedPlan
from fpl.web.templating import templates


def render(name, page):
    return templates.env.get_template(name).render(page=page)


def test_evals_page_shows_the_latest_run_and_the_groups():
    html = render("evals.html", evals_page())

    assert "18 / 20" in html
    assert "USD 0.0099 per case" in html
    assert "3 runs of 20 cases" in html
    assert "step19d-glm-5-3-cloud-t0-r3" in html
    assert "not reviewed" in html and "not scored" in html
    assert 'href="/answers/step19e-glm-5-3-cloud-t0-r1/ambiguous-player-name"' in html


def test_history_fragment_holds_only_the_results():
    full = render("history.html", history_page())
    fragment = render("history_results.html", history_page())

    assert full.count('id="history-count"') == 1
    assert "<html" not in fragment
    assert 'hx-swap-oob="true"' in fragment
    assert 'href="/history?page=2"' in fragment


def test_answer_page_renders_markdown_and_escapes_html():
    page = answer_page()
    page.case.answer = "**Bold** <script>alert(1)</script>"
    page.case.question = "<b>Question</b>"

    html = render("answer.html", page)

    assert "<strong>Bold</strong>" in html
    assert "<script>alert" not in html
    assert "&lt;b&gt;Question" in html


def test_answer_page_shows_a_failed_run():
    html = render("answer.html", answer_page("step19-gpt-oss-120b-cloud-t0-r1", "player-history"))

    assert "No answer. The run stopped with ValidationError." in html


def test_team_page_shows_the_squad_and_the_injury_news():
    html = render("team.html", team_page())

    assert "£1.5m" in html
    assert "Player 1 <" in html
    assert "Knee injury - 75% chance of playing" in html
    assert 'href="/team?id=1&amp;box=transfers"' in html


def test_team_page_names_the_transfer_to_make():
    html = render("team_result.html", team_page("transfers", transfers_answer(make_transfers=True)))

    assert "Make this transfer" in html
    assert "<dd>Player 15</dd>" in html
    assert "<dd>Player 16 (£6.5m)</dd>" in html
    assert "About 2.2 points better" in html
    assert "Player 13 (C)" in html and "Player 14 (V)" in html


def test_team_page_says_when_no_transfer_is_worth_it():
    html = render("team_result.html", team_page("transfers", transfers_answer(make_transfers=False)))

    assert "Make no transfer" in html
    assert "Buy" not in html.split("</nav>")[1]


def test_team_page_shows_only_the_chips_that_are_left():
    page = team_page("chips", chips_answer(["bboost (until GW19)", "wildcard (until GW19)"]))

    html = render("team_result.html", page)

    assert "Bench Boost" in html and "GW19" in html and "about 11.0 extra points" in html
    assert "Triple Captain" not in html
    assert "You also have a Wildcard" in html


def test_team_page_without_chips():
    html = render("team_result.html", team_page("chips", chips_answer([])))

    assert "You have no chips left" in html


@pytest.mark.parametrize("name, page", [
    ("team.html", team_page()),
    ("evals.html", evals_page()),
    ("history.html", history_page()),
    ("answer.html", answer_page()),
])
def test_pages_need_no_inline_script_or_style(name, page):
    html = render(name, page)

    assert not re.search(r"<script(?![^>]*\bsrc=)", html)
    assert " style=" not in html


def test_plans_show_who_chose_what_and_the_real_points():
    saved = SavedGameweek(17, True, [
        SavedPlan("Projection model", gameweek_plan(), 58),
        SavedPlan("Kimi K3.1 Pro", gameweek_plan("Triple Captain", chip="3xc"), 61),
        SavedPlan("", gameweek_plan("1 transfer", buys=["Player 16"]), 49),
    ])
    html = render("team_result.html", team_page("plans", plans_answer([saved], {17: OwnResult(60, "Player 13", "3xc")})))

    table = html[html.index("<tbody>"):]
    order = [table.index(text) for text in ("Your real team", "Projection model", "Kimi K3.1 Pro", "Not chosen")]
    assert order == sorted(order)
    assert "Plays Triple Captain now." in table
    assert "<td>58</td>" in html and "<td>60</td>" in html
    assert 'type="password"' in html


def test_a_known_visitor_sees_no_passcode_field():
    page = team_page("plans", plans_answer())
    page.knows_passcode = True

    html = render("team_result.html", page)

    assert "Ask the models" in html and 'type="password"' not in html


def test_the_line_up_is_a_pitch_and_a_list():
    html = render("team_result.html", team_page("transfers", transfers_answer(make_transfers=False)))

    assert 'class="pitch"' in html and 'class="lineup-list"' in html
    assert html.count('class="shirt-name"') == 15
