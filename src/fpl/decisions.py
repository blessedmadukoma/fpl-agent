"""Keep what a manager decided for a gameweek: the plan, the captain, a points target and the reason.

FPL shows what the manager really did after the deadline. That can differ, so both stay.
"""

import sqlite3
from contextlib import closing
from dataclasses import astuple, dataclass
from pathlib import Path


@dataclass
class Decision:
    plan: str
    captain: str
    target: int | None
    reason: str


class Decisions:
    def __init__(self, path: Path) -> None:
        self._path = path
        self._run("""create table if not exists team_decisions (entry_id integer, gw integer,
                     plan text, captain text, target integer, reason text, primary key (entry_id, gw))""")
        if self._run("select 1 from sqlite_master where name = 'decisions'"):
            self._run("""insert or ignore into team_decisions
                         select entry_id, gw, plan, captain, target, reason from decisions order by rowid desc""")

    def save(self, entry_id: int, gw: int, decision: Decision) -> None:
        self._run("insert or replace into team_decisions values (?, ?, ?, ?, ?, ?)", (entry_id, gw, *astuple(decision)))

    def by_gameweek(self, entry_id: int) -> dict[int, Decision]:
        rows = self._run("select gw, plan, captain, target, reason from team_decisions where entry_id = ?", (entry_id,))
        return {gw: Decision(*fields) for gw, *fields in rows}

    def _run(self, sql: str, parameters: tuple = ()) -> list[tuple]:
        with closing(sqlite3.connect(self._path)) as con, con:
            return con.execute(sql, parameters).fetchall()
