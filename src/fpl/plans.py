"""Save the plans for each gameweek, then show what each one scored.

Scores do not include automatic substitutions. They compare decisions, so they differ from the FPL total.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import duckdb
import pandas as pd

from fpl.options import GameweekOptions, GameweekPlan
from fpl.storage import query, replace_rows, table_exists

PROJECTION_MODEL = "Projection model"
NOT_CHOSEN = ""


@dataclass
class SavedPlan:
    chosen_by: str
    plan: GameweekPlan
    actual_points: int | None = None


@dataclass
class SavedGameweek:
    gw: int
    finished: bool
    plans: list[SavedPlan]


def save_options(con: duckdb.DuckDBPyConnection, entry_id: int, options: GameweekOptions) -> None:
    """Replace the plans of this gameweek. The choices of the language models stay."""
    _save(con, "option", entry_id, options, [
        (PROJECTION_MODEL if number == options.model_choice else NOT_CHOSEN, plan)
        for number, plan in enumerate(options.plans)])


def save_choice(con: duckdb.DuckDBPyConnection, entry_id: int, options: GameweekOptions,
                model: str, plan: GameweekPlan) -> None:
    _save(con, "choice", entry_id, options, [(model, plan)], chosen_by=model)


def _save(con, kind: str, entry_id: int, options: GameweekOptions, plans: list[tuple[str, GameweekPlan]],
          **keys) -> None:
    owner = {"season": options.season, "gw": options.gw, "entry_id": entry_id, "kind": kind}
    replace_rows(con, "saved_plans", pd.DataFrame([
        {**owner, "chosen_by": chosen_by, "saved_at": datetime.now(UTC), "plan": plan.model_dump_json()}
        for chosen_by, plan in plans]), **owner, **keys)


def models_asked_today(con: duckdb.DuckDBPyConnection, entry_id: int, season: str, gw: int) -> set[str]:
    if not table_exists(con, "saved_plans"):
        return set()
    rows = query(con, """
        select chosen_by from saved_plans
        where kind = 'choice' and entry_id = ? and season = ? and gw = ? and saved_at >= ?""",
                 [entry_id, season, gw, datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)])
    return set(rows.chosen_by)


def saved_gameweeks(con: duckdb.DuckDBPyConnection, entry_id: int, season: str) -> list[SavedGameweek]:
    """Newest gameweek first. Choices come before the plans that nobody chose."""
    if not table_exists(con, "saved_plans"):
        return []
    rows = query(con, """
        select p.gw, p.chosen_by, p.plan, e.finished
        from saved_plans p join events e on e.season = p.season and e.gw = p.gw
        where p.entry_id = ? and p.season = ?
        order by p.gw desc, p.chosen_by = '', p.kind desc, p.chosen_by""", [entry_id, season])

    gameweeks = []
    for gw, group in rows.groupby("gw", sort=False):
        finished = bool(group.finished.iloc[0])
        stats = query(con, "select element, total_points, minutes from player_gw where season = ? and gw = ?",
                      [season, gw]).set_index("element") if finished else None
        saved = [(row.chosen_by, GameweekPlan.model_validate_json(row.plan)) for row in group.itertuples()]
        chosen = {_key(plan) for chosen_by, plan in saved if chosen_by}
        gameweeks.append(SavedGameweek(int(gw), finished, [
            SavedPlan(chosen_by, plan, None if stats is None else actual_points(plan, stats))
            for chosen_by, plan in saved if chosen_by or _key(plan) not in chosen]))
    return gameweeks


def actual_points(plan: GameweekPlan, stats: pd.DataFrame) -> int:
    """The points that this plan scored. The vice-captain counts when the captain did not play."""
    points, minutes = stats.total_points, stats.minutes
    captain = plan.captain if minutes.get(plan.captain, 0) > 0 else plan.vice_captain
    team = plan.xi + (plan.bench if plan.chip == "bboost" else [])
    total = sum(points.get(player.element_id, 0) for player in team)
    total += points.get(captain, 0) * (2 if plan.chip == "3xc" else 1)
    return round(total) - 4 * plan.hits


def _key(plan: GameweekPlan) -> tuple:
    return plan.chip, plan.captain, tuple(sorted(player.element_id for player in plan.xi))
