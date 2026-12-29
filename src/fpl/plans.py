"""Save the plans for each gameweek, then show what each one scored.

Scores do not include automatic substitutions. They compare decisions, so they differ from the FPL total.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import get_args

import duckdb
import pandas as pd

from fpl.options import GameweekOptions, GameweekPlan, Goal
from fpl.storage import query, replace_rows, table_exists

PROJECTION_MODEL = "Projection model"
NOT_CHOSEN = ""
WEEK_GOAL = ", this gameweek only"


@dataclass
class SavedPlan:
    chosen_by: str
    plan: GameweekPlan
    actual_points: int | None = None
    saved_at: datetime = datetime.min.replace(tzinfo=UTC)


@dataclass
class SavedGameweek:
    gw: int
    finished: bool
    plans: list[SavedPlan]


@dataclass
class PlanGroup:
    """One plan and everyone who chose it."""

    plan: GameweekPlan
    choices: list[SavedPlan]
    actual_points: int | None

    @property
    def recommended(self) -> bool:
        return any(saved.chosen_by == PROJECTION_MODEL for saved in self.choices)


@dataclass
class LiveChoice:
    """A choice for a real gameweek. Only the owner sees whose team it was for."""

    entry_id: int
    gw: int
    finished: bool
    goal: Goal
    saved: SavedPlan
    projection_points: int | None


def save_options(con: duckdb.DuckDBPyConnection, entry_id: int, options: GameweekOptions) -> None:
    """Replace the plans of this gameweek. The choices of the language models stay."""
    best_now = options.best_now.model_copy(update={"reason": (
        f"The most expected points in GW{options.gw}. This goal ignores what chips and transfers are worth later.")})
    _save(con, "option", entry_id, options, [
        *((NOT_CHOSEN, plan.model_copy(update={"reason": ""})) for plan in options.plans),
        (_signature(PROJECTION_MODEL, "season"), options.plans[options.model_choice]),
        (_signature(PROJECTION_MODEL, "week"), best_now)])


def save_choice(con: duckdb.DuckDBPyConnection, entry_id: int, options: GameweekOptions,
                model: str, goal: Goal, plan: GameweekPlan) -> None:
    chosen_by = _signature(model, goal)
    _save(con, "choice", entry_id, options, [(chosen_by, plan)], chosen_by=chosen_by)


def _signature(name: str, goal: Goal) -> str:
    return name + WEEK_GOAL if goal == "week" else name


def _save(con, kind: str, entry_id: int, options: GameweekOptions, plans: list[tuple[str, GameweekPlan]],
          **keys) -> None:
    owner = {"season": options.season, "gw": options.gw, "entry_id": entry_id, "kind": kind}
    replace_rows(con, "saved_plans", pd.DataFrame([
        {**owner, "chosen_by": chosen_by, "saved_at": datetime.now(UTC), "plan": plan.model_dump_json()}
        for chosen_by, plan in plans]), **owner, **keys)


def models_asked_today(con: duckdb.DuckDBPyConnection, entry_id: int, season: str, gw: int, goal: Goal) -> set[str]:
    if not table_exists(con, "saved_plans"):
        return set()
    rows = query(con, """
        select chosen_by from saved_plans
        where kind = 'choice' and entry_id = ? and season = ? and gw = ? and saved_at >= ?""",
                 [entry_id, season, gw, datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)])
    return {name.removesuffix(WEEK_GOAL) for name in rows.chosen_by if name.endswith(WEEK_GOAL) == (goal == "week")}


def saved_gameweeks(con: duckdb.DuckDBPyConnection, entry_id: int, season: str, goal: Goal) -> list[SavedGameweek]:
    """Newest gameweek first. Choices for this goal come before the plans that nobody chose for it."""
    if not table_exists(con, "saved_plans"):
        return []
    rows = query(con, """
        select p.gw, p.chosen_by, p.plan, p.saved_at, e.finished
        from saved_plans p join events e on e.season = p.season and e.gw = p.gw
        where p.entry_id = ? and p.season = ?
        order by p.gw desc, p.chosen_by = '', p.kind desc, p.chosen_by""", [entry_id, season])

    gameweeks = []
    for gw, group in rows.groupby("gw", sort=False):
        finished = bool(group.finished.iloc[0])
        stats = query(con, "select element, total_points, minutes from player_gw where season = ? and gw = ?",
                      [season, gw]).set_index("element") if finished else None
        plans = [_saved_plan(row, stats) for row in group.itertuples()
                 if row.chosen_by == NOT_CHOSEN or row.chosen_by.endswith(WEEK_GOAL) == (goal == "week")]
        plans.sort(key=lambda saved: (saved.chosen_by == NOT_CHOSEN, saved.chosen_by != PROJECTION_MODEL))
        gameweeks.append(SavedGameweek(int(gw), finished, plans))
    return gameweeks


def _saved_plan(row, stats: pd.DataFrame | None) -> SavedPlan:
    plan = GameweekPlan.model_validate_json(row.plan)
    return SavedPlan(row.chosen_by.removesuffix(WEEK_GOAL), plan,
                     None if stats is None else actual_points(plan, stats), row.saved_at.tz_convert("UTC").to_pydatetime())


def group_plans(plans: Iterable[SavedPlan]) -> list[PlanGroup]:
    """Put equal plans together, with the newest numbers, from the most expected points to the fewest."""
    groups = {}
    for saved in sorted(plans, key=lambda saved: saved.saved_at, reverse=True):
        groups.setdefault(_key(saved.plan), PlanGroup(saved.plan, [], saved.actual_points))
    for saved in plans:
        if saved.chosen_by:
            groups[_key(saved.plan)].choices.append(saved)
    return sorted(groups.values(), key=lambda group: -group.plan.expected_points)


def live_choices(con: duckdb.DuckDBPyConnection, season: str) -> list[LiveChoice]:
    """Every choice for every team, newest gameweek first."""
    if not table_exists(con, "saved_plans"):
        return []
    teams = query(con, "select distinct entry_id from saved_plans where season = ? order by entry_id", [season])
    choices = []
    for entry_id in teams.entry_id:
        for goal in get_args(Goal):
            for week in saved_gameweeks(con, int(entry_id), season, goal):
                chosen = {saved.chosen_by: saved for saved in week.plans if saved.chosen_by}
                if PROJECTION_MODEL not in chosen:
                    continue
                choices += [LiveChoice(int(entry_id), week.gw, week.finished, goal, saved, chosen[PROJECTION_MODEL].actual_points)
                            for saved in chosen.values()]
    return sorted(choices, key=lambda choice: -choice.gw)


def actual_points(plan: GameweekPlan, stats: pd.DataFrame) -> int:
    """The points that this plan scored. The vice-captain counts when the captain did not play."""
    points, minutes = stats.total_points, stats.minutes
    captain = plan.captain if minutes.get(plan.captain, 0) > 0 else plan.vice_captain
    team = plan.xi + (plan.bench if plan.chip == "bboost" else [])
    total = sum(points.get(player.element_id, 0) for player in team)
    total += points.get(captain, 0) * (2 if plan.chip == "3xc" else 1)
    return round(total) - 4 * plan.hits


def _key(plan: GameweekPlan) -> tuple:
    return plan.chip, plan.captain, tuple(plan.buys), tuple(sorted(player.element_id for player in plan.xi))
