"""Legal plans for the next GW: the ones the projection model and the language models choose from."""

from __future__ import annotations

from dataclasses import replace
from typing import Literal

import duckdb
import pandas as pd
from pydantic import BaseModel

from fpl.context import load_context
from fpl.optimise.chip_decision import CHIPS, ChipOption, chip_projection_gws
from fpl.optimise.solver import GwPlan, SolverSettings, optimise
from fpl.projections import registry
from fpl.projections.horizon import horizon_table
from fpl.recommend import recommend_from_projections
from fpl.team_state import TeamState

Goal = Literal["season", "week"]
HORIZON = 4
THRESHOLD = 2.0


class PlanPlayer(BaseModel):
    element_id: int
    name: str
    position: str
    club: str
    expected_points: float
    news: str | None = None


class GameweekPlan(BaseModel):
    title: str
    chip: str | None
    sells: list[str]
    buys: list[str]
    xi: list[PlanPlayer]
    bench: list[PlanPlayer]
    captain: int
    vice_captain: int
    hits: int
    horizon_gain: float | None
    chips_kept: list[str] = []
    reason: str = ""

    @property
    def expected_points(self) -> float:
        points = sum(player.expected_points for player in self.xi)
        points += self.player(self.captain).expected_points * (2 if self.chip == "3xc" else 1)
        if self.chip == "bboost":
            points += sum(player.expected_points for player in self.bench)
        return points - 4 * self.hits

    def player(self, element_id: int) -> PlanPlayer:
        return next(player for player in self.xi + self.bench if player.element_id == element_id)


class GameweekOptions(BaseModel):
    season: str
    gw: int
    plans: list[GameweekPlan]
    model_choice: int
    free_transfers: int
    chips: list[ChipOption]

    @property
    def best_now(self) -> GameweekPlan:
        return max(self.plans, key=lambda plan: plan.expected_points)


def build_options(context: dict, con: duckdb.DuckDBPyConnection) -> GameweekOptions:
    """Solve the plans worth comparing. The first one never makes a transfer or plays a chip."""
    team = context["team"]
    ctx = load_context(con, context["manifest"]["season"], context["manifest"]["gw"])
    gws = list(range(ctx.gw, min(ctx.gw + HORIZON, 39)))
    chip_gws = chip_projection_gws(team, ctx.gw)
    ep = horizon_table(ctx, registry.build("full", con, ctx.season, first_gw=ctx.gw), sorted(set(gws + chip_gws)))
    result = recommend_from_projections(
        ctx, team, ep[gws], SolverSettings(), THRESHOLD, chip_ep=ep[chip_gws] if chip_gws else None)

    clubs = con.execute("select team_id, short_name from teams where season = ?", [ctx.season]).df()
    players = ctx.state.set_index("element").assign(
        club=lambda state: state.team.map(clubs.set_index("team_id").short_name), ep=ep[ctx.gw])

    hold, transfers = result.hold.gws[0], result.plan.gws[0]
    chosen = transfers if result.make_transfers else hold
    plans = [_plan("No transfer", hold, players, horizon_gain=0.0)]
    if transfers.buy:
        plans.append(_plan(_transfer_title(transfers), transfers, players, horizon_gain=result.gain))
    model_choice = len(plans) - 1 if result.make_transfers else 0

    available = {text.split(" ", 1)[0] for text in team.chips_available}
    moves = f" and {_transfer_title(chosen).lower()}" if result.make_transfers else ""
    for chip in ("3xc", "bboost"):
        if chip in available:
            plans.append(_plan(CHIPS[chip][0] + moves, chosen, players, chip=chip,
                               horizon_gain=result.gain if result.make_transfers else 0.0))
    if "freehit" in available and f"freehit (GW{ctx.gw - 1})" not in team.chips_used:
        plans.append(_plan("Free Hit", _free_hit(ep[[ctx.gw]], ctx.state, team), players, chip="freehit"))

    decision = result.chip_decision
    if decision.chip is not None:
        model_choice = next(number for number, plan in enumerate(plans) if plan.chip == decision.chip)
    plans[model_choice].reason = decision.reason
    for plan in plans:
        plan.chips_kept = [option.name for option in decision.options if option.available and option.chip != plan.chip]

    return GameweekOptions(season=ctx.season, gw=ctx.gw, plans=plans, model_choice=model_choice,
                           free_transfers=team.free_transfers,
                           chips=[option for option in decision.options if option.available])


def _free_hit(ep: pd.DataFrame, state: pd.DataFrame, team: TeamState) -> GwPlan:
    return optimise(ep, state, replace(team, free_transfers=15), SolverSettings(max_free_transfers=15)).gws[0]


def _transfer_title(plan: GwPlan) -> str:
    return "1 transfer" if len(plan.buy) == 1 else f"{len(plan.buy)} transfers"


def _plan(title: str, plan: GwPlan, players: pd.DataFrame, chip: str | None = None,
          horizon_gain: float | None = None) -> GameweekPlan:
    def details(element: int) -> PlanPlayer:
        row = players.loc[element]
        return PlanPlayer(element_id=element, name=row.web_name, position=row.position, club=row.club,
                          expected_points=round(float(row.ep), 2), news=None if row.status == "a" else row.news)

    return GameweekPlan(
        title=title, chip=chip, sells=[players.at[p, "web_name"] for p in plan.sell],
        buys=[players.at[p, "web_name"] for p in plan.buy], xi=[details(p) for p in plan.xi],
        bench=[details(p) for p in plan.bench], captain=plan.captain, vice_captain=plan.vice, hits=plan.hits,
        horizon_gain=horizon_gain)
