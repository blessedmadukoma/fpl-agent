"""The projection model can choose a chip, also the Free Hit."""

from types import SimpleNamespace

import pandas as pd
import pytest

from fpl import options
from fpl.optimise.chip_decision import ChipDecision, ChipOption
from fpl.optimise.solver import GwPlan, Plan


def gw_plan(buy=(), sell=()):
    return GwPlan(gw=18, buy=list(buy), sell=list(sell), xi=list(range(1, 12)), bench=[12, 13, 14, 15], captain=1, vice=2,
                  free_transfers=1, hits=0, expected_points=24.0)


def project(ctx, gws):
    """Player 16 scores more than the others, and his extra points come from goals."""
    rows = [{"element": element, "gw": gw, "fixture_id": match, "opponent": 2, "home": match == 1,
             "ep": 2.0 if element == 16 else 1.0} for element in range(1, 17) for gw in gws for match in (1, 2)]
    rows = pd.DataFrame(rows).assign(**dict.fromkeys(options.SOURCES, 0.0))
    return rows.assign(pts_goals=rows.ep)


@pytest.fixture
def build(monkeypatch):
    def build(chip, make_transfers=False):
        state = pd.DataFrame({"element": range(1, 17), "web_name": [f"P{n}" for n in range(1, 17)], "position": "MID",
                              "team": 1, "status": "a", "news": "", "now_cost": 60})
        clubs = pd.DataFrame({"team_id": [1, 2], "short_name": ["ARS", "LEE"]})
        ctx = SimpleNamespace(gw=18, season="2026-27", state=state, teams=clubs)
        team = SimpleNamespace(chips_available=("freehit (until GW19)", "3xc (until GW19)"), chips_used=(), free_transfers=1,
                               selling_prices=lambda: {15: 50})
        available = [ChipOption("3xc", "Triple Captain", True, 19, 5.0, 18, 5.0, 18, 5.0),
                     ChipOption("freehit", "Free Hit", True, 19, 4.7, 19, 5.2, 19, 5.2),
                     ChipOption("bboost", "Bench Boost", False)]
        decision = ChipDecision("save", chip, "The reason.", [18, 19], available, [])
        transfers = gw_plan(buy=[16], sell=[15])
        result = SimpleNamespace(hold=Plan(0.0, [gw_plan()]), plan=Plan(3.0, [transfers]), gain=3.0,
                                 make_transfers=make_transfers, chip_decision=decision)
        monkeypatch.setattr(options, "load_context", lambda con, season, gw: ctx)
        monkeypatch.setattr(options, "chip_projection_gws", lambda team, gw: [18, 19])
        monkeypatch.setattr(options.registry, "build", lambda *args, **kwargs: SimpleNamespace(project=project))
        monkeypatch.setattr(options, "recommend_from_projections", lambda *args, **kwargs: result)
        monkeypatch.setattr(options, "_free_hit", lambda ep, state, team: gw_plan(buy=[16], sell=[15]))
        return options.build_options({"team": team, "manifest": {"season": "2026-27", "gw": 18}}, None)
    return build


@pytest.mark.parametrize("chip, make_transfers, title, kept", [
    (None, False, "No transfer", ["Triple Captain", "Free Hit"]),
    (None, True, "1 transfer", ["Triple Captain", "Free Hit"]),
    ("freehit", False, "Free Hit", ["Triple Captain"]),
    ("3xc", True, "Triple Captain and 1 transfer", ["Free Hit"]),
])
def test_the_projection_model_chooses_the_plan_of_its_chip_decision(build, chip, make_transfers, title, kept):
    result = build(chip, make_transfers)

    choice = result.plans[result.model_choice]
    assert (choice.title, choice.chips_kept) == (title, kept)


def test_the_reason_gives_the_numbers_behind_the_choice(build):
    def reason(chip, make_transfers):
        result = build(chip, make_transfers)
        return result.plans[result.model_choice].reason

    assert reason("freehit", False) == (
        "The Free Hit adds about 4.7 points now. GW19 shows 5.2, but later projections are less certain, so the model "
        "takes 10% off for each week of waiting. The chip expires after GW19.")
    assert reason("3xc", True) == ("The Triple Captain adds about 5.0 points now. The chip expires after GW19. "
                                   "The transfers add about 3.0 points over GW18 to GW21.")
    assert reason(None, True).startswith("Keep the Triple Captain: GW18 looks better for it. Keep the Free Hit: GW19")


def test_a_transfer_says_why_and_who_they_play(build):
    [move] = {plan.title: plan for plan in build(None, True).plans}["1 transfer"].moves

    assert (move.sell.name, move.sell.price, move.buy.name, move.buy.price) == ("P15", 50, "P16", 60)
    assert [match.opponent for match in move.buy.matches[:2]] == ["LEE (H)", "LEE (A)"]
    assert move.reason == "P16 is expected to score 8.0 more points over GW18 to GW21, mostly from goals (+8.0)."


def test_a_cheaper_player_explains_the_money(build, monkeypatch):
    monkeypatch.setattr(options, "_free_hit", lambda ep, state, team: gw_plan())
    frame = project(None, [18, 19, 20, 21])
    players = pd.DataFrame({"position": "MID", "web_name": ["P15", "P16"], "club": "ARS", "news": "", "now_cost": [50, 60]},
                           index=[15, 16])

    [move] = options._moves(gw_plan(buy=[15], sell=[16]), players, frame.assign(match="LEE (H)"),
                            SimpleNamespace(selling_prices=lambda: {16: 60}), [18, 19, 20, 21])

    assert move.reason == ("P15 is expected to score 8.0 fewer points over GW18 to GW21, "
                           "but this sale frees £1.0m for the other transfers.")


def test_each_player_shows_every_match_of_the_gameweek(build):
    assert build(None).plans[0].xi[0].fixture == "LEE (H), LEE (A)"


def test_triple_captain_counts_the_captain_three_times(build):
    plans = {plan.title: plan.expected_points for plan in build(None).plans}

    assert plans == {"No transfer": 24.0, "1 transfer": 24.0, "Triple Captain": 26.0, "Free Hit": 24.0}
