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


@pytest.fixture
def build(monkeypatch):
    def build(chip, make_transfers=False):
        state = pd.DataFrame({"element": range(1, 17), "web_name": [f"P{n}" for n in range(1, 17)], "position": "MID",
                              "team": 1, "status": "a", "news": ""})
        ctx = SimpleNamespace(gw=18, season="2026-27", state=state)
        team = SimpleNamespace(chips_available=("freehit (until GW19)", "3xc (until GW19)"), chips_used=(), free_transfers=1)
        available = [ChipOption("3xc", "Triple Captain", True, 19), ChipOption("freehit", "Free Hit", True, 19),
                     ChipOption("bboost", "Bench Boost", False)]
        decision = ChipDecision("save", chip, "The reason.", [18, 19], available, [])
        transfers = gw_plan(buy=[16], sell=[15])
        result = SimpleNamespace(hold=Plan(0.0, [gw_plan()]), plan=Plan(3.0, [transfers]), gain=3.0,
                                 make_transfers=make_transfers, chip_decision=decision)
        clubs = SimpleNamespace(df=lambda: pd.DataFrame({"team_id": [1], "short_name": ["ARS"]}))
        monkeypatch.setattr(options, "load_context", lambda con, season, gw: ctx)
        monkeypatch.setattr(options, "chip_projection_gws", lambda team, gw: [18, 19])
        monkeypatch.setattr(options.registry, "build", lambda *args, **kwargs: None)
        monkeypatch.setattr(options, "horizon_table",
                            lambda ctx, model, gws: pd.DataFrame(2.0, index=range(1, 17), columns=gws))
        monkeypatch.setattr(options, "recommend_from_projections", lambda *args, **kwargs: result)
        monkeypatch.setattr(options, "_free_hit", lambda ep, state, team: gw_plan(buy=[16], sell=[15]))
        return options.build_options({"team": team, "manifest": {"season": "2026-27", "gw": 18}},
                                     SimpleNamespace(execute=lambda sql, params: clubs))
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
    assert (choice.title, choice.chips_kept, choice.reason) == (title, kept, "The reason.")


def test_triple_captain_counts_the_captain_three_times(build):
    plans = {plan.title: plan.expected_points for plan in build(None).plans}

    assert plans == {"No transfer": 24.0, "1 transfer": 24.0, "Triple Captain": 26.0, "Free Hit": 24.0}
