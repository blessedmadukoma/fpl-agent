"""Checks that compare our code with the official numbers."""

from __future__ import annotations

import json
from dataclasses import dataclass

import pandas as pd

from fpl.scoring import Rules, score
from fpl.storage import query, table_exists


@dataclass
class ScoringCheck:
    season: str
    source: str
    checked: int
    skipped: int
    mismatches: pd.DataFrame


def load_rules(con, season: str) -> Rules:
    game_config = query(con, "select game_config from rules where season = ?", [season])
    if game_config.empty:
        raise LookupError(f"No scoring rules stored for {season}. Run the loader first.")
    return Rules.from_game_config(json.loads(game_config.iloc[0, 0]))


def check_scoring(con, season: str) -> ScoringCheck:
    """Recompute every player's points and list the rows that differ from FPL's total_points.

    Uses per-fixture rows where we have them (history), else GW rows with one fixture.
    Floors (goals conceded, saves) apply per fixture, so double-GW totals cannot be checked.
    """
    rules, source, skipped = load_rules(con, season), "player_fixture", 0
    rows = query(con, "select * from player_fixture where season = ?", [season]) if table_exists(con, source) else pd.DataFrame()
    if rows.empty:
        all_rows = query(con, "select * from player_gw where season = ?", [season])
        rows = all_rows[all_rows.n_fixtures == 1]
        source, skipped = "player_gw", len(all_rows) - len(rows)

    checked = rows.assign(ours=rows.apply(lambda row: score(row.to_dict(), row["position"], rules), axis=1))
    columns = ["gw", "element", "position", "minutes", "total_points", "ours"]
    return ScoringCheck(season, source, len(rows), skipped, checked.loc[checked.ours != checked.total_points, columns])
