"""Remember which public teams people open, so the owner can compare the advice with the results.

It holds the team number, the team name, the action and the time. It holds no IP address and no personal data.
"""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


@dataclass
class TeamVisits:
    entry_id: int
    team_name: str
    visits: int
    questions: int
    last_seen: datetime


class Visits:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._run("create table if not exists visits (at text, entry_id integer, team_name text, action text)")

    def add(self, entry_id: int, team_name: str, action: str) -> None:
        self._run("insert into visits values (?, ?, ?, ?)",
                  (datetime.now(UTC).isoformat(timespec="seconds"), entry_id, team_name, action))

    def teams(self) -> list[TeamVisits]:
        """One row for each team, the most recent visitor first."""
        rows = self._run("""
            select entry_id, team_name, sum(action = 'open'), sum(action = 'ask'), max(at)
            from visits group by entry_id order by max(at) desc""")
        return [TeamVisits(*row[:4], datetime.fromisoformat(row[4])) for row in rows]

    def _run(self, sql: str, parameters: tuple = ()) -> list[tuple]:
        with closing(sqlite3.connect(self._path)) as con, con:
            return con.execute(sql, parameters).fetchall()
