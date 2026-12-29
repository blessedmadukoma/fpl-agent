"""Answer the team page from live FPL data, for any public team ID.

Every plan comes from the projections and the solver. A language model can only choose between them.

One lock guards everything: DuckDB allows one writer, and one calculation at a time keeps a small
server responsive.
"""

from __future__ import annotations

import hmac
import logging
import threading
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

import httpx

from fpl.advisers import ADVISERS, GOALS, AdviserError, Goal, ask, signature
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
from fpl.options import GameweekOptions, build_options
from fpl.plans import SavedGameweek, models_asked_today, save_choice, save_options, saved_gameweeks
from fpl.storage import connect, connect_path
from fpl.team_state import NoSquadYet, TeamState, current_team

log = logging.getLogger(__name__)

REFRESH_AFTER = timedelta(minutes=30)
MAX_TEAMS_PER_REFRESH = 100
MAX_WAIT_S = 120
CHIP_HORIZON = 6
MAX_MODEL_ANSWERS_PER_DAY = 30
RESULTS_SHOWN = 6

Box = Literal["squad", "transfers", "chips", "plans"]


@dataclass
class OwnResult:
    points: int
    captain: str
    chip: str | None


@dataclass
class PlansAnswer:
    target_gw: int
    as_of: datetime
    options: GameweekOptions | None
    gameweeks: list[SavedGameweek]
    own_results: dict[int, OwnResult]
    models_to_ask: dict[Goal, list[str]]

    @property
    def advisers(self) -> list[str]:
        return list(ADVISERS.values())


Answer = MyTeamSchema | RecommendationResult | ChipValuesResult | PlansAnswer


class LiveError(Exception):
    """A reason the visitor can read."""


@dataclass
class LiveData:
    created_at: datetime
    gw: int
    deadline: datetime
    teams: dict[int, TeamState] = field(default_factory=dict)
    answers: dict[tuple[int, Box], Answer | GameweekOptions] = field(default_factory=dict)
    own_results: dict[tuple[int, int], OwnResult] = field(default_factory=dict)


class LiveTeams:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = FplClient(settings, save_raw=False)
        self._lock = threading.Lock()
        self._data: LiveData | None = None
        self._model_answers: Counter = Counter()

    def warm_up(self) -> None:
        with self._lock:
            self._refresh()

    def answer(self, entry_id: int, box: Box) -> tuple[TeamState, Answer]:
        if box == "plans":
            return self._plans(entry_id)
        with self._turn():
            data = self._before_deadline()
            team = self._team(data, entry_id)
            if (entry_id, box) not in data.answers:
                data.answers[entry_id, box] = self._calculate(data, team, box)
            return team, data.answers[entry_id, box]

    def may_ask(self, passcode: str) -> bool:
        """Model requests cost money, so they stay off until both the key and the passcode are set."""
        expected = self._settings.ask_passcode
        return bool(self._settings.llm_api_key and expected) and hmac.compare_digest(
            passcode.encode(), expected.encode())

    def ask_models(self, entry_id: int, passcode: str, goal: Goal) -> list[str]:
        """Let each model choose a plan, at most once a day for each team and goal. Return the names that failed."""
        if not self.may_ask(passcode):
            raise LiveError("This passcode is not correct.")
        with self._turn():
            data = self._before_deadline()
            options = self._options(data, self._team(data, entry_id))
            with connect_path(self._settings.db_path, read_only=True) as con:
                models = self._models_to_ask(con, entry_id, options)[goal]
            today = datetime.now(UTC).date()
            if self._model_answers[today] + len(models) > MAX_MODEL_ANSWERS_PER_DAY:
                raise LiveError("The models have answered enough questions for today. Try again tomorrow.")
            self._model_answers[today] += len(models)

        if not models:
            raise LiveError("The models already chose for this team and this goal today.")
        with ThreadPoolExecutor(len(models)) as pool:
            choices = list(pool.map(lambda model: self._ask(model, options, goal), models))

        with self._turn(), connect(self._settings) as con:
            for model, plan in zip(models, choices):
                if plan is not None:
                    save_choice(con, entry_id, options, signature(model, goal), plan)
        return [ADVISERS[model] for model, plan in zip(models, choices) if plan is None]

    def _models_to_ask(self, con, entry_id: int, options: GameweekOptions) -> dict[Goal, list[str]]:
        asked = models_asked_today(con, entry_id, options.season, options.gw)
        return {goal: [model for model in ADVISERS if signature(model, goal) not in asked] for goal in GOALS}

    def _ask(self, model: str, options: GameweekOptions, goal: Goal):
        try:
            return ask(self._settings, model, options, goal)
        except AdviserError as error:
            log.warning("%s gave no choice: %s", model, error)
            return None

    def _plans(self, entry_id: int) -> tuple[TeamState, PlansAnswer]:
        with self._turn():
            data = self._fresh_data()
            team = self._team(data, entry_id)
            options = self._options(data, team) if data.deadline > datetime.now(UTC) else None
            with connect_path(self._settings.db_path, read_only=True) as con:
                gameweeks = saved_gameweeks(con, entry_id, self._settings.current_season)[:RESULTS_SHOWN]
                models = self._models_to_ask(con, entry_id, options) if options and self._settings.ask_passcode else {}
                own_results = {
                    week.gw: self._own_result(con, data, entry_id, week.gw) for week in gameweeks if week.finished}
            return team, PlansAnswer(data.gw, data.created_at, options, gameweeks, own_results,
                                     {goal: [ADVISERS[model] for model in left] for goal, left in models.items() if left})

    def _options(self, data: LiveData, team: TeamState) -> GameweekOptions:
        if (team.entry_id, "plans") not in data.answers:
            with connect_path(self._settings.db_path, read_only=True) as con:
                options = build_options(self._context(data, team), con)
            with connect(self._settings) as con:
                save_options(con, team.entry_id, options)
            data.answers[team.entry_id, "plans"] = options
        return data.answers[team.entry_id, "plans"]

    def _own_result(self, con, data: LiveData, entry_id: int, gw: int) -> OwnResult:
        if (entry_id, gw) not in data.own_results:
            picks = self._client.entry_picks(entry_id, gw)
            captain = next(pick["element"] for pick in picks["picks"] if pick["is_captain"])
            name = con.execute("select web_name from state where season = ? and gw = ? and element = ?",
                               [self._settings.current_season, data.gw, captain]).fetchone()[0]
            week = picks["entry_history"]
            data.own_results[entry_id, gw] = OwnResult(
                week["points"] - week["event_transfers_cost"], name, picks["active_chip"])
        return data.own_results[entry_id, gw]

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
        return data

    def _before_deadline(self) -> LiveData:
        data = self._fresh_data()
        if data.deadline <= datetime.now(UTC):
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

    def _context(self, data: LiveData, team: TeamState) -> dict:
        manifest = {
            "snapshot_id": f"live_{data.created_at:%Y%m%d_%H%M%S}", "created_at": data.created_at,
            "season": self._settings.current_season, "gw": data.gw, "deadline": data.deadline,
        }
        return {"snapshot": manifest, "manifest": manifest, "payload": {"bank": team.bank}, "team": team}

    def _calculate(self, data: LiveData, team: TeamState, box: Box) -> Answer:
        context = self._context(data, team)
        with connect_path(self._settings.db_path, read_only=True) as con:
            match box:
                case "squad":
                    return get_my_team(context, con)
                case "transfers":
                    return get_recommendation(context, con, RecommendationInput())
                case "chips":
                    return get_chip_values(context, con, ChipValuesInput(horizon=CHIP_HORIZON))
