"""Answer the team page from live FPL data, for any public team ID and without a language model.

One lock guards everything: DuckDB allows one writer, and one calculation at a time keeps a small
server responsive.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx

from fpl.agent.schemas import (
    ChipValuesInput,
    ChipValuesResult,
    MyTeamSchema,
    RecommendationInput,
    RecommendationResult,
)
from fpl.agent.tools import get_chip_values, get_my_team, get_recommendation
from fpl.config import Settings
from fpl.fplapi import FplClient
from fpl.ingest.current import update_current
from fpl.ingest.history import ensure_history
from fpl.ingest.odds import load_odds
from fpl.storage import connect, connect_path
from fpl.team_state import NoSquadYet, TeamState, current_team

REFRESH_AFTER = timedelta(minutes=30)
MAX_TEAMS_PER_REFRESH = 100
MAX_WAIT_S = 120
CHIP_HORIZON = 6

Box = Literal["squad", "transfers", "chips"]
Answer = MyTeamSchema | RecommendationResult | ChipValuesResult


class LiveError(Exception):
    """A reason the visitor can read."""


@dataclass
class LiveData:
    created_at: datetime
    gw: int
    deadline: datetime
    teams: dict[int, TeamState] = field(default_factory=dict)
    answers: dict[tuple[int, Box], Answer] = field(default_factory=dict)


class LiveTeams:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = FplClient(settings, save_raw=False)
        self._lock = threading.Lock()
        self._data: LiveData | None = None

    def warm_up(self) -> None:
        with self._lock:
            self._refresh()

    def answer(self, entry_id: int, box: Box) -> tuple[TeamState, Answer]:
        with self._turn():
            data = self._fresh_data()
            team = self._team(data, entry_id)
            if (entry_id, box) not in data.answers:
                data.answers[entry_id, box] = self._calculate(data, team, box)
            return team, data.answers[entry_id, box]

    @contextmanager
    def _turn(self) -> Iterator[None]:
        if not self._lock.acquire(timeout=MAX_WAIT_S):
            raise LiveError("Other teams are being worked out. Try again in a minute.")
        try:
            yield
        finally:
            self._lock.release()

    def _fresh_data(self) -> LiveData:
        now = datetime.now(UTC)
        data = self._data
        if data is None or now - data.created_at > REFRESH_AFTER:
            data = self._refresh()
        if data.deadline <= now:
            raise LiveError(
                f"The GW{data.gw} deadline has passed. New suggestions start when its last match is finished.")
        return data

    def _refresh(self) -> LiveData:
        with connect(self._settings) as con:
            summary = update_current(self._client, con)
            ensure_history(self._settings, con, summary["finished_gws"])
            load_odds(self._settings, con, self._settings.current_season)
        self._data = LiveData(
            created_at=datetime.now(UTC), gw=summary["next_gw"],
            deadline=summary["next_deadline"].to_pydatetime())
        return self._data

    def _team(self, data: LiveData, entry_id: int) -> TeamState:
        if entry_id in data.teams:
            return data.teams[entry_id]
        if len(data.teams) >= MAX_TEAMS_PER_REFRESH:
            raise LiveError("Too many teams were loaded in the last half hour. Try again later.")
        try:
            with connect_path(self._settings.db_path, read_only=True) as con:
                _, team = current_team(con, self._client, entry_id)
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
            raise LiveError(f"FPL has no team with the ID {entry_id}.") from error
        except NoSquadYet as error:
            raise LiveError("This team has not played a gameweek yet, so FPL does not show its squad.") from error
        data.teams[entry_id] = team
        return team

    def _calculate(self, data: LiveData, team: TeamState, box: Box) -> Answer:
        manifest = {
            "snapshot_id": f"live_{data.created_at:%Y%m%d_%H%M%S}", "created_at": data.created_at,
            "season": self._settings.current_season, "gw": data.gw, "deadline": data.deadline,
        }
        context = {"snapshot": manifest, "manifest": manifest, "payload": {"bank": team.bank}, "team": team}
        with connect_path(self._settings.db_path, read_only=True) as con:
            match box:
                case "squad":
                    return get_my_team(context, con)
                case "transfers":
                    return get_recommendation(context, con, RecommendationInput())
                case "chips":
                    return get_chip_values(context, con, ChipValuesInput(horizon=CHIP_HORIZON))
