"""What was knowable at a GW deadline. Every projection takes one of these as input.

The leakage rule lives here and nowhere else: `history` only holds GWs before `gw`, and
`state` is the last snapshot before the deadline. A model that only reads a GwContext
cannot see the future.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from fpl.config import Settings
from fpl.storage import query


@dataclass(frozen=True)
class GwContext:
    season: str
    gw: int
    deadline: pd.Timestamp
    state: pd.DataFrame
    history: pd.DataFrame
    fixtures: pd.DataFrame
    teams: pd.DataFrame

    def past_fixtures(self) -> pd.DataFrame:
        return self.fixtures[self.fixtures.gw < self.gw]


def load_context(con, season: str, gw: int) -> GwContext:
    def rows(table: str, where: str = "") -> pd.DataFrame:
        return query(con, f"select * from {table} where season = ? {where}", [season, gw] if where else [season])

    event, state = rows("events", "and gw = ?"), rows("state", "and gw = ?")
    if event.empty or state.empty:
        raise LookupError(f"No deadline or pre-deadline state for {season} GW{gw}. Run `fpl update`.")
    return GwContext(season, gw, event.deadline.iloc[0], state, rows("player_gw", "and gw < ? order by gw"), rows("fixtures"),
                     rows("teams"))


def next_gw(con, season: str = Settings.current_season) -> int:
    """The first GW that has not finished: the one you are picking a team for."""
    return int(query(con, "select min(gw) as gw from events where season = ? and not finished", [season]).gw.iloc[0])
