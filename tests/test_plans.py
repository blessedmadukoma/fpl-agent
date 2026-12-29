"""Saved plans keep the last version before the deadline, then show what they scored."""

import duckdb
import pandas as pd
import pytest
from fixtures.web.pages import gameweek_options, gameweek_plan

from fpl.plans import (
    SavedPlan, actual_points, group_plans, live_choices, models_asked_today, save_choice, save_options, saved_gameweeks,
)


@pytest.fixture
def con():
    with duckdb.connect() as con:
        events = pd.DataFrame({"season": "2026-27", "gw": [17, 18], "finished": [True, False]})
        points = pd.DataFrame({"season": "2026-27", "gw": 17, "element": range(1, 16), "total_points": 2.0, "minutes": 90.0})
        points.loc[points.element == 13, "total_points"] = 10.0
        con.execute("create table events as select * from events")
        con.execute("create table player_gw as select * from points")
        yield con


def test_no_plans_are_saved_at_first(con):
    assert saved_gameweeks(con, 1, "2026-27", "season") == []
    assert models_asked_today(con, 1, "2026-27", 18, "season") == set()


def test_new_options_replace_the_old_ones_and_keep_the_model_choices(con):
    options = gameweek_options()
    save_options(con, 1, options)
    save_choice(con, 1, options, "GLM 5.4", "season", options.plans[2])
    save_options(con, 1, options.model_copy(update={"model_choice": 1}))

    [week] = saved_gameweeks(con, 1, "2026-27", "season")

    assert [(saved.chosen_by, saved.plan.title, saved.actual_points) for saved in week.plans] == [
        ("Projection model", "1 transfer", None), ("GLM 5.4", "Triple Captain", None), ("", "No transfer", None),
        ("", "1 transfer", None), ("", "Triple Captain", None)]
    assert models_asked_today(con, 1, "2026-27", 18, "season") == {"GLM 5.4"}


def test_each_goal_shows_only_its_own_choices(con):
    options = gameweek_options()
    save_options(con, 1, options)
    save_choice(con, 1, options, "GLM 5.4", "season", options.plans[0])
    save_choice(con, 1, options, "Kimi K3.1 Pro", "week", options.plans[2])

    [season] = saved_gameweeks(con, 1, "2026-27", "season")
    [week] = saved_gameweeks(con, 1, "2026-27", "week")

    assert [(saved.chosen_by, saved.plan.title) for saved in season.plans] == [
        ("Projection model", "No transfer"), ("GLM 5.4", "No transfer"), ("", "No transfer"), ("", "1 transfer"),
        ("", "Triple Captain")]
    assert [(saved.chosen_by, saved.plan.title) for saved in week.plans] == [
        ("Projection model", options.best_now.title), ("Kimi K3.1 Pro", "Triple Captain"), ("", "No transfer"),
        ("", "1 transfer"), ("", "Triple Captain")]
    assert week.plans[0].plan.reason.startswith("The most expected points in GW18.")
    assert all(not saved.plan.reason for saved in season.plans + week.plans if not saved.chosen_by)
    assert models_asked_today(con, 1, "2026-27", 18, "week") == {"Kimi K3.1 Pro"}


def test_a_finished_gameweek_shows_the_real_points_of_every_plan(con):
    save_options(con, 1, gameweek_options(gw=17))
    save_options(con, 1, gameweek_options(gw=18))
    save_options(con, 2, gameweek_options(gw=17))

    weeks = saved_gameweeks(con, 1, "2026-27", "season")

    assert [week.gw for week in weeks] == [18, 17]
    assert {saved.plan.title: saved.actual_points for saved in weeks[1].plans} == {
        "No transfer": 40, "1 transfer": 40, "Triple Captain": 50}


def test_equal_plans_are_shown_once_from_the_most_points_to_the_fewest():
    hold, transfer = gameweek_plan(), gameweek_plan("1 transfer", buys=["Player 16"], points=4.5)
    another_captain = gameweek_plan(captain=14, points=5.0)

    groups = group_plans([
        SavedPlan("Projection model", hold), SavedPlan("GLM 5.4", transfer), SavedPlan("Kimi K3.1 Pro", transfer),
        SavedPlan("", hold), SavedPlan("", transfer), SavedPlan("", another_captain)])

    assert [(group.plan.title, [saved.chosen_by for saved in group.choices]) for group in groups] == [
        ("No transfer", []), ("1 transfer", ["GLM 5.4", "Kimi K3.1 Pro"]), ("No transfer", ["Projection model"])]
    assert [group.recommended for group in groups] == [False, False, True]


def test_live_choices_compare_each_model_with_the_projection_model(con):
    options = gameweek_options(gw=17)
    for entry_id in (1, 2):
        save_options(con, entry_id, options)
    save_options(con, 1, gameweek_options(gw=18))
    save_choice(con, 1, options, "GLM 5.4", "season", options.plans[2])

    choices = live_choices(con, "2026-27")

    assert [choice.gw for choice in choices] == [18, 18, 17, 17, 17, 17, 17]
    [glm] = [choice for choice in choices if choice.saved.chosen_by == "GLM 5.4"]
    assert (glm.goal, glm.finished, glm.saved.actual_points, glm.projection_points) == ("season", True, 50, 40)


def test_plans_from_the_first_version_do_not_stop_the_live_choices(con):
    save_options(con, 1, gameweek_options(gw=17))
    con.execute("delete from saved_plans where chosen_by like '%only'")

    assert [(choice.goal, choice.saved.chosen_by) for choice in live_choices(con, "2026-27")] == [
        ("season", "Projection model")]


def stats(**minutes):
    frame = pd.DataFrame({"total_points": 2.0, "minutes": 90.0}, index=range(1, 16))
    frame.loc[13] = [10.0, minutes.get("captain", 90.0)]
    return frame


@pytest.mark.parametrize("plan, frame, points", [
    (gameweek_plan(), stats(), 40),
    (gameweek_plan(chip="3xc"), stats(), 50),
    (gameweek_plan(chip="bboost"), stats(), 48),
    (gameweek_plan(), stats(captain=0.0), 32),
    (gameweek_plan().model_copy(update={"hits": 1}), stats(), 36),
])
def test_points_follow_the_captain_the_chip_and_the_hits(plan, frame, points):
    assert actual_points(plan, frame) == points
