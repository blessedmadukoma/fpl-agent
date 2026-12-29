"""Prepare the team page from live FPL data, for any public team ID.

Every plan comes from the projections and the solver. A language model can only choose between them.

A visitor reads a view that was prepared before. A background thread renews the views, so only the first
visit of a new team waits for a calculation. One lock guards the calculations: DuckDB allows one writer,
and one calculation at a time keeps a small server responsive.
"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import get_args

import httpx
import pandas as pd
from pydantic import TypeAdapter, ValidationError

from fpl.advisers import ADVISERS, AdviserError, ask
from fpl.agent.schemas import SquadPlayerSchema
from fpl.agent.tools import get_my_team
from fpl.config import Settings
from fpl.fplapi import FplClient
from fpl.ingest.current import update_current
from fpl.ingest.history import ensure_history
from fpl.ingest.odds import load_odds
from fpl.news import (
    WINDOW, PlayerNews, clubs_to_check, find_articles, known_articles, last_check, load_news, read_article, save_club,
)
from fpl.optimise.chip_decision import ChipOption
from fpl.options import GameweekOptions, Goal, build_options
from fpl.plans import (
    LiveChoice,
    SavedGameweek,
    live_choices,
    models_asked_today,
    save_choice,
    save_options,
    saved_gameweeks,
)
from fpl.storage import connect, connect_path, query, replace_rows, table_exists
from fpl.team_state import NoSquadYet, TeamState, current_team

log = logging.getLogger(__name__)

RENEW_EVERY_S = 30 * 60
MAX_KEPT_TEAMS = 20
MAX_NEW_TEAMS = 100
MAX_WAIT_S = 120
MAX_MODEL_ANSWERS_PER_DAY = 30
RESULTS_SHOWN = 8


@dataclass
class OwnResult:
    """What the manager really did. FPL publishes it after the deadline."""

    points: int
    captain: str
    chip: str | None
    transfers: int
    starters: list[int]


@dataclass
class PlayerFlag:
    """The official FPL news about a player who may not play."""

    name: str
    club: str
    chance: int | None
    news: str
    added: datetime | None


@dataclass
class TeamView:
    """Everything that the team page shows."""

    entry_id: int
    team_name: str
    based_on_gw: int
    gw: int
    deadline: datetime
    as_of: datetime
    bank_in_tenths: int
    free_transfers: int
    chips: list[ChipOption]
    squad: list[SquadPlayerSchema]
    players: dict[int, str]
    flags: list[PlayerFlag]
    gameweeks: dict[Goal, list[SavedGameweek]]
    own_results: dict[int, OwnResult]
    models_to_ask: dict[Goal, list[str]]

    @property
    def locked(self) -> bool:
        return self.deadline <= datetime.now(UTC)


VIEW = TypeAdapter(TeamView)


class LiveError(Exception):
    """A reason the visitor can read."""


@dataclass
class LiveData:
    created_at: datetime
    gw: int
    deadline: datetime
    new_teams: int = 0
    options: dict[int, GameweekOptions] = field(default_factory=dict)
    own_results: dict[tuple[int, int], OwnResult] = field(default_factory=dict)


class LiveTeams:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = FplClient(settings, save_raw=False)
        self._lock = threading.Lock()
        self._data: LiveData | None = None
        self._views: dict[int, TeamView] = {}
        self._seen: dict[int, datetime] = {}
        self._model_answers: Counter = Counter()
        self.choices: list[LiveChoice] = []
        self.news: dict[int, list[PlayerNews]] = {}
        self.news_check: tuple[int, datetime] | None = None

    def run(self) -> None:
        """Show the saved views at once, then renew them for as long as the server runs."""
        self.load_saved()
        while True:
            try:
                self.renew()
                self.read_news()
            except Exception:
                log.exception("The views were not renewed. The old ones stay in use.")
            time.sleep(RENEW_EVERY_S)

    def load_saved(self) -> None:
        if not self._settings.db_path.exists():
            return
        with self._turn(), connect_path(self._settings.db_path, read_only=True) as con:
            if not table_exists(con, "team_views"):
                return
            for row in query(con, "select * from team_views").itertuples():
                self._seen[row.entry_id] = row.seen.to_pydatetime()
                try:
                    self._views[row.entry_id] = VIEW.validate_json(row.view)
                except ValidationError:
                    log.warning("The view of team %d comes from another version, so it is calculated again.", row.entry_id)
            self.choices = live_choices(con, self._settings.current_season)

    def renew(self) -> None:
        """Load the FPL data and prepare the views again, the most recent visitors first."""
        with self._turn():
            data = self._refresh()
        entry_ids = sorted(self._seen, key=self._seen.get, reverse=True)
        for entry_id in entry_ids[MAX_KEPT_TEAMS:]:
            self._forget(entry_id)
        for entry_id in entry_ids[:MAX_KEPT_TEAMS]:
            try:
                with self._turn():
                    self._views[entry_id] = self._prepare(data, entry_id)
            except LiveError as error:
                log.warning("Team %d is not shown any more: %s", entry_id, error)
                self._forget(entry_id)
        with self._turn():
            self._save()

    def _forget(self, entry_id: int) -> None:
        self._seen.pop(entry_id, None)
        self._views.pop(entry_id, None)

    def read_news(self) -> None:
        """Read what managers say in the last 60 hours before a deadline. No visitor can start this."""
        data, settings, season = self._data, self._settings, self._settings.current_season
        if not (settings.tavily_api_key and settings.llm_api_key):
            return
        with self._turn(), connect_path(settings.db_path, read_only=True) as con:
            players = query(con, "select element, web_name, team, news_added from state where season = ? and gw = ?",
                            [season, data.gw])
            clubs, known = clubs_to_check(con, season, data.gw), known_articles(con, season, data.gw)
            self.news, self.news_check = load_news(con, season, data.gw), last_check(con, season, data.gw)
        if not data.deadline - WINDOW <= datetime.now(UTC) < data.deadline:
            return
        for club in clubs.itertuples():
            try:
                articles = [article for article in find_articles(settings, club.name, data.deadline) if article.url not in known]
            except httpx.HTTPError as error:
                log.warning("No news search for %s: %s", club.name, type(error).__name__)
                continue
            squad = players[players.team == club.team_id]
            found = {article.url: (article, read_article(settings, club.name, article, squad)) for article in articles}
            known |= set(found)
            with self._turn(), connect(settings) as con:
                save_club(con, season, data.gw, club.team_id, found)
                self.news, self.news_check = load_news(con, season, data.gw), last_check(con, season, data.gw)

    def ready_view(self, entry_id: int) -> TeamView | None:
        """The prepared view, without a wait."""
        view = self._views.get(entry_id)
        if view is not None:
            self._seen[entry_id] = datetime.now(UTC)
        return view

    def view(self, entry_id: int) -> TeamView:
        """The view of a team, calculated now if this is its first visit."""
        if (view := self.ready_view(entry_id)) is not None:
            return view
        with self._turn():
            if entry_id not in self._views:
                data = self._data or self._refresh()
                if data.new_teams >= MAX_NEW_TEAMS:
                    raise LiveError("Too many new teams came in the last half hour. Try again later.")
                data.new_teams += 1
                self._views[entry_id] = self._prepare(data, entry_id)
                self._seen[entry_id] = datetime.now(UTC)
                self._save()
            return self._views[entry_id]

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
            data = self._data or self._refresh()
            if data.deadline <= datetime.now(UTC):
                raise LiveError(f"The GW{data.gw} deadline has passed, so the models cannot choose any more.")
            if entry_id not in data.options:
                self._prepare(data, entry_id)
            options = data.options[entry_id]
            with connect_path(self._settings.db_path, read_only=True) as con:
                models = self._models_to_ask(con, entry_id, options, goal)
            today = datetime.now(UTC).date()
            if self._model_answers[today] + len(models) > MAX_MODEL_ANSWERS_PER_DAY:
                raise LiveError("The models have answered enough questions for today. Try again tomorrow.")
            self._model_answers[today] += len(models)

        if not models:
            raise LiveError("The models already chose for this team and this goal today.")
        with ThreadPoolExecutor(len(models)) as pool:
            choices = list(pool.map(lambda model: self._ask(model, options, goal), models))

        with self._turn():
            with connect(self._settings) as con:
                for model, plan in zip(models, choices):
                    if plan is not None:
                        save_choice(con, entry_id, options, ADVISERS[model], goal, plan)
            self._views[entry_id] = self._prepare(data, entry_id)
            self._seen[entry_id] = datetime.now(UTC)
            self._save()
        return [ADVISERS[model] for model, plan in zip(models, choices) if plan is None]

    def _models_to_ask(self, con, entry_id: int, options: GameweekOptions, goal: Goal) -> list[str]:
        asked = models_asked_today(con, entry_id, options.season, options.gw, goal)
        return [model for model, name in ADVISERS.items() if name not in asked]

    def _ask(self, model: str, options: GameweekOptions, goal: Goal):
        try:
            return ask(self._settings, model, options, goal)
        except AdviserError as error:
            log.warning("%s gave no choice: %s", model, error)
            return None

    def _prepare(self, data: LiveData, entry_id: int) -> TeamView:
        with connect_path(self._settings.db_path, read_only=True) as con:
            team = self._team(con, entry_id)
            context = self._context(data, team)
            squad = get_my_team(context, con)
            if data.deadline > datetime.now(UTC) and entry_id not in data.options:
                data.options[entry_id] = build_options(context, con)
        options = data.options.get(entry_id)
        if options is not None:
            with connect(self._settings) as con:
                save_options(con, entry_id, options)

        season = self._settings.current_season
        can_ask = options is not None and self._settings.ask_passcode
        with connect_path(self._settings.db_path, read_only=True) as con:
            gameweeks = {goal: saved_gameweeks(con, entry_id, season, goal)[:RESULTS_SHOWN] for goal in get_args(Goal)}
            played = [week.gw for week in gameweeks["season"] if week.finished or data.deadline <= datetime.now(UTC)]
            shown = set(team.elements) | {player.element_id for plan in (options.plans if options else [])
                                          for player in plan.xi + plan.bench}
            players = query(con, """
                select element, web_name, short_name, chance, news, news_added
                from state join teams on teams.team_id = state.team and teams.season = state.season
                where state.season = ? and gw = ? order by web_name""", [season, data.gw])
            players = players[players.element.isin(shown)]
            return TeamView(
                entry_id=entry_id, team_name=team.team_name, based_on_gw=team.based_on_gw, gw=data.gw,
                deadline=data.deadline, as_of=data.created_at, bank_in_tenths=team.bank,
                free_transfers=team.free_transfers, chips=options.chips if options else [],
                squad=squad.squad_players, gameweeks=gameweeks, players=dict(zip(players.element, players.web_name)),
                flags=[PlayerFlag(row.web_name, row.short_name, None if pd.isna(row.chance) else int(row.chance), row.news,
                                  None if pd.isna(row.news_added) else row.news_added.tz_convert("UTC").to_pydatetime())
                       for row in players[players.news != ""].itertuples()],
                own_results={gw: self._own_result(con, data, entry_id, gw) for gw in played},
                models_to_ask={goal: [ADVISERS[model] for model in self._models_to_ask(con, entry_id, options, goal)]
                               if can_ask else [] for goal in get_args(Goal)})

    def _save(self) -> None:
        views = pd.DataFrame([
            {"entry_id": entry_id, "seen": self._seen[entry_id], "view": VIEW.dump_json(view).decode()}
            for entry_id, view in self._views.items()])
        with connect(self._settings) as con:
            if table_exists(con, "team_views"):
                con.execute("delete from team_views")
            if not views.empty:
                replace_rows(con, "team_views", views)
            self.choices = live_choices(con, self._settings.current_season)

    def _own_result(self, con, data: LiveData, entry_id: int, gw: int) -> OwnResult:
        if (entry_id, gw) not in data.own_results:
            picks = self._client.entry_picks(entry_id, gw)
            week, team = picks["entry_history"], picks["picks"]
            captain = next(pick["element"] for pick in team if pick["is_captain"])
            name = con.execute("select web_name from state where season = ? and gw = ? and element = ?",
                               [self._settings.current_season, data.gw, captain]).fetchone()[0]
            data.own_results[entry_id, gw] = OwnResult(
                week["points"] - week["event_transfers_cost"], name, picks["active_chip"], week["event_transfers"],
                [pick["element"] for pick in team if pick["position"] <= 11])
        return data.own_results[entry_id, gw]

    @contextmanager
    def _turn(self) -> Iterator[None]:
        if not self._lock.acquire(timeout=MAX_WAIT_S):
            raise LiveError("Other teams are being worked out. Try again in a minute.")
        try:
            yield
        finally:
            self._lock.release()

    def _refresh(self) -> LiveData:
        with connect(self._settings) as con:
            summary = update_current(self._client, con)
            ensure_history(self._settings, con, summary["finished_gws"])
            load_odds(self._settings, con, self._settings.current_season)
        self._data = LiveData(
            created_at=datetime.now(UTC), gw=summary["next_gw"],
            deadline=summary["next_deadline"].to_pydatetime())
        return self._data

    def _team(self, con, entry_id: int) -> TeamState:
        try:
            _, team = current_team(con, self._client, entry_id)
        except httpx.HTTPStatusError as error:
            if error.response.status_code != 404:
                raise
            raise LiveError(f"FPL has no team with the ID {entry_id}.") from error
        except NoSquadYet as error:
            raise LiveError("This team has not played a gameweek yet, so FPL does not show its squad.") from error
        return team

    def _context(self, data: LiveData, team: TeamState) -> dict:
        manifest = {
            "snapshot_id": f"live_{data.created_at:%Y%m%d_%H%M%S}", "created_at": data.created_at,
            "season": self._settings.current_season, "gw": data.gw, "deadline": data.deadline,
        }
        return {"snapshot": manifest, "manifest": manifest, "payload": {"bank": team.bank}, "team": team}
