"""Put the pieces together: projections for the next GWs, your squad, and the solver."""

from __future__ import annotations

from dataclasses import dataclass, replace

import pandas as pd

from fpl.config import Settings
from fpl.context import GwContext
from fpl.fplapi import FplClient
from fpl.optimise.chip_decision import ChipDecision, assess_chips, chip_projection_gws
from fpl.optimise.solver import Plan, SolverSettings, optimise
from fpl.projections import registry
from fpl.projections.horizon import horizon_table
from fpl.team_state import SquadPlayer, TeamState, current_team


@dataclass
class Recommendation:
    ctx: GwContext
    team: TeamState
    ep: pd.DataFrame
    plan: Plan
    hold: Plan
    threshold: float
    chip_decision: ChipDecision | None = None

    @property
    def gain(self) -> float:
        return self.plan.objective - self.hold.objective

    @property
    def make_transfers(self) -> bool:
        return bool(self.plan.gws[0].buy) and self.gain >= self.threshold

    @property
    def chosen(self) -> Plan:
        return self.plan if self.make_transfers else self.hold


def recommend_from_projections(ctx: GwContext, team: TeamState, ep: pd.DataFrame, settings: SolverSettings, threshold: float,
                               chip_ep: pd.DataFrame | None = None) -> Recommendation:
    """Compare transfers with holding the first GW using prepared projections."""
    plan, hold = optimise(ep, ctx.state, team, settings), optimise(ep, ctx.state, team, replace(settings, hold_first_gw=True))
    result = Recommendation(ctx, team, ep, plan, hold, threshold)
    first = result.chosen.gws[0]
    prices, sells_for = ctx.state.set_index("element").now_cost.astype(int), team.selling_prices()
    owned = {player.element: player for player in team.squad}
    after_transfers = replace(
        team, squad=tuple(owned.get(p) or SquadPlayer(p, int(prices[p]), int(prices[p])) for p in first.xi + first.bench),
        bank=team.bank + sum(sells_for[p] for p in first.sell) - sum(int(prices[p]) for p in first.buy),
        free_transfers=max(0, team.free_transfers - len(first.buy)))
    result.chip_decision = assess_chips(ep if chip_ep is None else chip_ep, ctx.state, after_transfers)
    return result


def recommend(con, client: FplClient, entry_id: int, model: str = "shrunk_blend", horizon: int = 4,
              threshold: float = 2.0, settings: SolverSettings = SolverSettings()) -> Recommendation:
    ctx, team = current_team(con, client, entry_id)
    gws, chip_gws = list(range(ctx.gw, min(ctx.gw + horizon, 39))), chip_projection_gws(team, ctx.gw)
    projector = registry.build(model, con, Settings.current_season, first_gw=ctx.gw)
    ep = horizon_table(ctx, projector, sorted(set(gws + chip_gws)))
    return recommend_from_projections(ctx, team, ep[gws], settings, threshold, chip_ep=ep[chip_gws] if chip_gws else None)
