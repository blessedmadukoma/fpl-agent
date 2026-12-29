"""Multi-GW transfer optimiser: a mixed-integer linear program (MILP)

Decision per player p and GW g: in the squad (x), in the XI (y), captain (c), bought, sold.
Constraints: squad rules, club limit, budget with selling prices, free-transfer rollover.
Objective: discounted expected points of XI + captain, a little for the bench, minus hits.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd
import pulp

from fpl.team_state import TeamState

SQUAD_QUOTA = {"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3}
XI_RANGE = {"GKP": (1, 1), "DEF": (3, 5), "MID": (2, 5), "FWD": (1, 3)}
CLUB_LIMIT = 3


@dataclass(frozen=True)
class SolverSettings:
    bench_weight: float = 0.15
    decay: float = 0.9
    hit_cost: int = 4
    max_hits_per_gw: int = 0
    max_free_transfers: int = 5
    free_transfer_bonus: float = 0.01
    allow_transfers: bool = True
    hold_first_gw: bool = False
    candidates_per_position: int = 50
    time_limit_s: int = 60


@dataclass
class GwPlan:
    gw: int
    buy: list[int]
    sell: list[int]
    xi: list[int]
    bench: list[int]
    captain: int
    vice: int
    free_transfers: int
    hits: int
    expected_points: float


@dataclass
class Plan:
    objective: float
    gws: list[GwPlan] = field(default_factory=list)


def optimise(ep: pd.DataFrame, players: pd.DataFrame, team: TeamState, settings: SolverSettings = SolverSettings()) -> Plan:
    """Best plan over the GWs in `ep` (players × GW columns of expected points).

    `players` needs element, position, team, now_cost (and optionally loan_ineligible_gws).
    """
    gws, info = list(ep.columns), players.set_index("element")
    pool = _candidate_pool(ep, info, team, settings)
    ep, info = ep.reindex(pool).fillna(0.0).clip(lower=0.0), info.loc[pool]
    position, cost, owned = info.position.to_dict(), info.now_cost.astype(int).to_dict(), set(team.elements)
    sell_value = cost | {p: price for p, price in team.selling_prices().items() if p in cost}

    model = pulp.LpProblem("fpl", pulp.LpMaximize)
    x, y, c, buy, sell = (model.add_variable_dicts(name, (pool, gws), lowBound=0, upBound=1, cat="Binary")
                          for name in ("squad", "xi", "captain", "buy", "sell"))
    free, carry = (model.add_variable_dicts(name, gws, lowBound=0, upBound=settings.max_free_transfers, cat="Integer")
                   for name in ("free", "carry"))
    has_carry = model.add_variable_dicts("has_carry", gws, cat="Binary")
    hits = model.add_variable_dicts("hits", gws, lowBound=0, cat="Integer")
    bank = model.add_variable_dicts("bank", gws, lowBound=0)
    big_m = 20

    def total(var, g, members=pool):
        return pulp.lpSum(var[p][g] for p in members)

    for i, g in enumerate(gws):
        used = total(buy, g)
        model += total(x, g) == 15
        model += total(y, g) == 11
        model += total(c, g) == 1
        for name, quota in SQUAD_QUOTA.items():
            members = [p for p in pool if position[p] == name]
            low, high = XI_RANGE[name]
            model += total(x, g, members) == quota
            model += total(y, g, members) >= low
            model += total(y, g, members) <= high
        for club in info.team.unique():
            model += total(x, g, [p for p in pool if info.at[p, "team"] == club]) <= CLUB_LIMIT
        for p in pool:
            model += y[p][g] <= x[p][g]
            model += c[p][g] <= y[p][g]
            model += x[p][g] == (int(p in owned) if i == 0 else x[p][gws[i - 1]]) + buy[p][g] - sell[p][g]
            model += buy[p][g] + sell[p][g] <= 1
            if g in _ineligible_gws(info, p):
                model += y[p][g] == 0
            if not settings.allow_transfers or (settings.hold_first_gw and i == 0):
                model += buy[p][g] == 0

        model += bank[g] == (team.bank if i == 0 else bank[gws[i - 1]]) + pulp.lpSum(
            sell_value[p] * sell[p][g] - cost[p] * buy[p][g] for p in pool)
        if i == 0:
            model += free[g] == team.free_transfers
        model += hits[g] >= used - free[g]
        model += hits[g] <= settings.max_hits_per_gw
        model += carry[g] <= free[g] - used + big_m * (1 - has_carry[g])
        model += carry[g] <= big_m * has_carry[g]
        if i + 1 < len(gws):
            model += free[gws[i + 1]] <= carry[g] + 1

    weight = {g: settings.decay**i for i, g in enumerate(gws)}
    points = pulp.lpSum(
        weight[g] * float(ep.at[p, g]) * (y[p][g] + c[p][g] + settings.bench_weight * (x[p][g] - y[p][g]))
        for p in pool for g in gws)
    penalties = pulp.lpSum(weight[g] * settings.hit_cost * hits[g] for g in gws)
    model += points - penalties + settings.free_transfer_bonus * pulp.lpSum(free[g] for g in gws)

    result = model.solve(_solver(settings))
    if result.status != pulp.LpSolveStatus.Optimal:
        raise RuntimeError(f"Solver finished with status {result.status_str}")

    plan = Plan(objective=float(pulp.value(points - penalties)))
    for g in gws:
        def chosen(var, g=g):
            return [p for p in pool if var[p][g].value() > 0.5]
        xi, [captain] = chosen(y), chosen(c)
        bench = [p for p in chosen(x) if p not in xi]
        plan.gws.append(GwPlan(
            gw=g, buy=chosen(buy), sell=chosen(sell), captain=captain,
            xi=sorted(xi, key=lambda p: (list(SQUAD_QUOTA).index(position[p]), -ep.at[p, g])),
            bench=sorted(bench, key=lambda p: (position[p] != "GKP", -ep.at[p, g])),
            vice=max((p for p in xi if p != captain), key=lambda p: ep.at[p, g]),
            free_transfers=round(free[g].value()), hits=round(hits[g].value()),
            expected_points=float(sum(ep.at[p, g] for p in xi) + ep.at[captain, g])))
    return plan


def _candidate_pool(ep: pd.DataFrame, info: pd.DataFrame, team: TeamState, settings: SolverSettings) -> list[int]:
    """Your players plus the best N per position by total expected points."""
    total = ep.sum(axis=1).rename("total").to_frame().join(info.position).sort_values("total", ascending=False)
    return sorted(set(total.groupby("position").head(settings.candidates_per_position).index) | set(team.elements))


def _ineligible_gws(info: pd.DataFrame, p: int) -> set[int]:
    if "loan_ineligible_gws" not in info.columns:
        return set()
    return {int(g) for g in str(info.at[p, "loan_ineligible_gws"]).split(",") if g.strip().isdigit()}


def _solver(settings: SolverSettings):
    if "HiGHS" in pulp.listSolvers(onlyAvailable=True):
        return pulp.HiGHS(msg=False, timeLimit=settings.time_limit_s)
    return pulp.PULP_CBC_CMD(msg=False, timeLimit=settings.time_limit_s)
