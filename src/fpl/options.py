"""Legal plans for the next GW: the ones the projection model and the language models choose from."""

from __future__ import annotations

from dataclasses import replace
from typing import Literal

import duckdb
import pandas as pd
from pydantic import BaseModel

from fpl.context import load_context
from fpl.optimise.chip_decision import CHIPS, DECAY, ChipDecision, ChipOption, chip_projection_gws
from fpl.optimise.solver import GwPlan, SolverSettings, optimise
from fpl.projections import registry
from fpl.projections.points import gw_totals
from fpl.recommend import recommend_from_projections
from fpl.team_state import TeamState

Goal = Literal["season", "week"]
HORIZON = 4
THRESHOLD = 2.0
SOURCES = {
    "pts_appearance": "playing time", "pts_goals": "goals", "pts_assists": "assists",
    "pts_clean_sheet": "clean sheets", "pts_conceded": "fewer goals conceded", "pts_saves": "saves",
    "pts_defcon": "defensive points", "pts_bonus": "bonus points",
}


class PlanPlayer(BaseModel):
    element_id: int
    name: str
    position: str
    club: str
    expected_points: float
    news: str | None = None
    fixture: str = ""


class Match(BaseModel):
    gw: int
    opponent: str
    expected_points: float


class MovePlayer(BaseModel):
    name: str
    club: str
    price: int
    news: str | None
    matches: list[Match]

    @property
    def expected_points(self) -> float:
        return sum(match.expected_points for match in self.matches)


class Move(BaseModel):
    sell: MovePlayer
    buy: MovePlayer
    reason: str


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
    moves: list[Move] = []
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
    projected = registry.build("full", con, ctx.season, first_gw=ctx.gw).project(ctx, sorted(set(gws + chip_gws)))
    ep = gw_totals(projected, ctx, sorted(set(gws + chip_gws)))
    result = recommend_from_projections(
        ctx, team, ep[gws], SolverSettings(), THRESHOLD, chip_ep=ep[chip_gws] if chip_gws else None)

    clubs = ctx.teams.set_index("team_id").short_name
    matches = projected[projected.gw.isin(gws)].sort_values(["gw", "fixture_id"])
    matches = matches.assign(match=[f"{clubs[row.opponent]} ({'H' if row.home else 'A'})" for row in matches.itertuples()])
    players = ctx.state.set_index("element").assign(club=lambda state: state.team.map(clubs), ep=ep[ctx.gw])
    players["fixture"] = matches[matches.gw == ctx.gw].groupby("element").match.agg(", ".join)
    players["fixture"] = players.fixture.fillna("No match")

    hold, transfers = result.hold.gws[0], result.plan.gws[0]
    chosen = transfers if result.make_transfers else hold
    moves = _moves(transfers, players, matches, team, gws)
    plans = [_plan("No transfer", hold, players, horizon_gain=0.0)]
    if transfers.buy:
        plans.append(_plan(_transfer_title(transfers), transfers, players, moves, horizon_gain=result.gain))
    model_choice = len(plans) - 1 if result.make_transfers else 0

    available = {text.split(" ", 1)[0] for text in team.chips_available}
    also = f" and {_transfer_title(chosen).lower()}" if result.make_transfers else ""
    for chip in ("3xc", "bboost"):
        if chip in available:
            plans.append(_plan(CHIPS[chip][0] + also, chosen, players, moves if also else [], chip=chip,
                               horizon_gain=result.gain if result.make_transfers else 0.0))
    if "freehit" in available and f"freehit (GW{ctx.gw - 1})" not in team.chips_used:
        plans.append(_plan("Free Hit", _free_hit(ep[[ctx.gw]], ctx.state, team), players, chip="freehit"))

    decision = result.chip_decision
    if decision.chip is not None:
        model_choice = next(number for number, plan in enumerate(plans) if plan.chip == decision.chip)
    plans[model_choice].reason = " ".join(filter(None, [
        _chip_reason(decision, ctx.gw),
        "" if decision.chip == "freehit" else _transfer_reason(result.gain if transfers.buy else None, gws)]))
    for plan in plans:
        plan.chips_kept = [option.name for option in decision.options if option.available and option.chip != plan.chip]

    return GameweekOptions(season=ctx.season, gw=ctx.gw, plans=plans, model_choice=model_choice,
                           free_transfers=team.free_transfers,
                           chips=[option for option in decision.options if option.available])


def _moves(plan: GwPlan, players: pd.DataFrame, matches: pd.DataFrame, team: TeamState, gws: list[int]) -> list[Move]:
    """Pair each sale with the purchase that takes its place, which has the same position."""
    by_position = {element: players.at[element, "position"] for element in plan.sell + plan.buy}
    pairs = zip(sorted(plan.sell, key=by_position.get), sorted(plan.buy, key=by_position.get))
    prices = players.now_cost.to_dict() | team.selling_prices()
    weeks = f"GW{gws[0]} to GW{gws[-1]}"
    moves = []
    for sold, bought in pairs:
        sell, buy = (_move_player(element, prices[element], players, matches) for element in (sold, bought))
        gained = buy.expected_points - sell.expected_points
        sources = (_points_by_source(matches, bought) - _points_by_source(matches, sold)).nlargest(2)
        reason = f"{buy.name} is expected to score {abs(gained):.1f} {'more' if gained >= 0 else 'fewer'} points over {weeks}"
        if gained >= 0:
            best = " and ".join(f"{SOURCES[name]} ({points:+.1f})" for name, points in sources.items() if points >= 0.3)
            reason += f", mostly from {best}" if best else ""
        elif sell.price > buy.price:
            reason += f", but this sale frees £{(sell.price - buy.price) / 10:.1f}m for the other transfers"
        moves.append(Move(sell=sell, buy=buy, reason=f"{reason}."))
    return sorted(moves, key=lambda move: move.sell.expected_points - move.buy.expected_points)


def _move_player(element: int, price: int, players: pd.DataFrame, matches: pd.DataFrame) -> MovePlayer:
    row = players.loc[element]
    return MovePlayer(name=row.web_name, club=row.club, price=price, news=row.news or None, matches=[
        Match(gw=match.gw, opponent=match.match, expected_points=round(float(match.ep), 2))
        for match in matches[matches.element == element].itertuples()])


def _points_by_source(matches: pd.DataFrame, element: int) -> pd.Series:
    return matches.loc[matches.element == element, list(SOURCES)].sum()


def _chip_reason(decision: ChipDecision, gw: int) -> str:
    valued = [option for option in decision.options if option.available and option.best_gain is not None]
    if decision.chip is None:
        return " ".join(f"Keep the {option.name}: GW{option.planned_gw} looks better for it."
                        for option in valued if option.planned_gw is not None)

    chip = next(option for option in valued if option.chip == decision.chip)
    reason = f"The {chip.name} adds about {chip.gain_now:.1f} points now."
    if chip.best_gw != gw:
        reason += (f" GW{chip.best_gw} shows {chip.best_gain:.1f}, but later projections are less certain, "
                   f"so the model takes {1 - DECAY:.0%} off for each week of waiting.")
    return f"{reason} The chip expires after GW{chip.expires_gw}."


def _transfer_reason(gain: float | None, gws: list[int]) -> str:
    if gain is None:
        return "No transfer adds points."
    weeks = f"GW{gws[0]} to GW{gws[-1]}"
    if gain >= THRESHOLD:
        return f"The transfers add about {gain:.1f} points over {weeks}."
    return f"The best transfers add only {gain:.1f} points over {weeks}, so the model keeps them for later."


def _free_hit(ep: pd.DataFrame, state: pd.DataFrame, team: TeamState) -> GwPlan:
    return optimise(ep, state, replace(team, free_transfers=15), SolverSettings(max_free_transfers=15)).gws[0]


def _transfer_title(plan: GwPlan) -> str:
    return "1 transfer" if len(plan.buy) == 1 else f"{len(plan.buy)} transfers"


def _plan(title: str, plan: GwPlan, players: pd.DataFrame, moves: list[Move] | None = None, chip: str | None = None,
          horizon_gain: float | None = None) -> GameweekPlan:
    def details(element: int) -> PlanPlayer:
        row = players.loc[element]
        return PlanPlayer(element_id=element, name=row.web_name, position=row.position, club=row.club,
                          expected_points=round(float(row.ep), 2), news=None if row.status == "a" else row.news,
                          fixture=row.fixture)

    return GameweekPlan(
        title=title, chip=chip, sells=[players.at[p, "web_name"] for p in plan.sell],
        buys=[players.at[p, "web_name"] for p in plan.buy], xi=[details(p) for p in plan.xi],
        bench=[details(p) for p in plan.bench], captain=plan.captain, vice_captain=plan.vice, hits=plan.hits,
        horizon_gain=horizon_gain, moves=moves or [])
