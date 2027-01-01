"""Keep what a visitor decided for a gameweek: the plan, the captain, a points target and the reason.

A decision belongs to the browser that saved it, because rivals can open the page of the same team.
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
        self._run("""create table if not exists decisions (browser text, entry_id integer, gw integer,
                     plan text, captain text, target integer, reason text, primary key (browser, entry_id, gw))""")

    def save(self, browser: str, entry_id: int, gw: int, decision: Decision) -> None:
        self._run("insert or replace into decisions values (?, ?, ?, ?, ?, ?, ?)",
                  (browser, entry_id, gw, *astuple(decision)))

    def by_gameweek(self, browser: str, entry_id: int) -> dict[int, Decision]:
        rows = self._run("select gw, plan, captain, target, reason from decisions where browser = ? and entry_id = ?",
                         (browser, entry_id))
        return {gw: Decision(*fields) for gw, *fields in rows}

    def _run(self, sql: str, parameters: tuple = ()) -> list[tuple]:
        with closing(sqlite3.connect(self._path)) as con, con:
            return con.execute(sql, parameters).fetchall()
