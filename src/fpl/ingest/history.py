"""Load historical data: last season's results (vaastav) and pre-deadline snapshots (fplcache).

- vaastav/Fantasy-Premier-League: one row per player per fixture, after the fixture.
- Randdalf/fplcache: raw bootstrap-static about four times a day since 2021. We take the
  last snapshot before each deadline: that is what a model could have known at the time.
"""

from __future__ import annotations

import json
import logging
import lzma
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from fpl.config import Settings
from fpl.ingest.current import LIVE_STATS, events_frame, rules_frame, state_frame, teams_frame
from fpl.ingest.download import download
from fpl.storage import query, replace_rows, table_exists

logger = logging.getLogger(__name__)

VAASTAV_URL = "https://raw.githubusercontent.com/vaastav/Fantasy-Premier-League/master/data/{season}/{file}"
FPLCACHE_REPO = "https://github.com/Randdalf/fplcache.git"
VAASTAV_POSITIONS = {"GK": "GKP", "GKP": "GKP", "DEF": "DEF", "MID": "MID", "FWD": "FWD"}


def _stored_gws(con, table: str, season: str) -> set[int]:
    return set(query(con, f"select gw from {table} where season = ?", [season]).gw) if table_exists(con, table) else set()


def _has_season(con, table: str, season: str) -> bool:
    return table_exists(con, table) and not query(con, f"select 1 from {table} where season = ? limit 1", [season]).empty


def ensure_history(settings: Settings, con, finished_gws: list[int]) -> None:
    """Load missing historical inputs before freezing, never during a tool call."""
    previous, current = settings.history_season, settings.current_season
    has_metadata = all(_has_season(con, table, previous) for table in ("events", "teams", "rules"))
    if not has_metadata or _stored_gws(con, "events", previous) - _stored_gws(con, "state", previous):
        logger.info("Loading historical snapshots for %s.", previous)
        load_states_from_fplcache(settings, con, previous)

    if not _has_season(con, "fixtures", previous) or _stored_gws(con, "events", previous) - _stored_gws(con, "player_gw", previous):
        logger.info("Loading historical results for %s.", previous)
        load_vaastav_season(settings, con, previous)

    if missing := set(finished_gws) - _stored_gws(con, "state", current):
        logger.info("Loading missing current-season snapshots: %s.", sorted(missing))
        load_states_from_fplcache(settings, con, current, with_metadata=False)
        if remaining := set(finished_gws) - _stored_gws(con, "state", current):
            logger.warning("Archive did not supply snapshots for %s GWs %s; these weeks cannot be used as minutes-model "
                           "training examples.", current, sorted(remaining))


class FplCache:
    """A blob-less git clone: we list every file, then download only the ones we need."""

    def __init__(self, settings: Settings) -> None:
        self.repo = (settings.cache_dir / "fplcache").resolve()

    def sync(self) -> None:
        if (self.repo / ".git").exists():
            self._git("fetch", "--filter=blob:none", "origin")
            self._git("reset", "--soft", "origin/HEAD")
        else:
            self.repo.parent.mkdir(parents=True, exist_ok=True)
            self._git("clone", "--filter=blob:none", "--no-checkout", FPLCACHE_REPO, str(self.repo), cwd=self.repo.parent)

    def index(self) -> pd.DataFrame:
        """Every snapshot path with its UTC timestamp (taken from the path)."""
        names = pd.Series(self._git("ls-tree", "-r", "--name-only", "HEAD", "cache").split())
        times = pd.to_datetime(names, format="cache/%Y/%m/%d/%H%M.json.xz", utc=True, errors="coerce")
        return pd.DataFrame({"path": names, "time": times}).dropna().sort_values("time", ignore_index=True)

    def read(self, paths: list[str]) -> dict[str, dict]:
        """Download (if needed) and parse snapshots."""
        if missing := [path for path in paths if not (self.repo / path).exists()]:
            self._git("checkout", "HEAD", "--", *missing)
        return {path: json.loads(lzma.open(self.repo / path).read()) for path in paths}

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(["git", *args], cwd=cwd or self.repo, capture_output=True, text=True, check=True).stdout


def load_states_from_fplcache(settings: Settings, con, season: str, with_metadata: bool = True) -> dict:
    """Write one pre-deadline `state` snapshot per past GW.

    With `with_metadata`, also write that season's events, teams and scoring rules. Use it for
    past seasons only: for the current season, `fpl update` writes fresher versions.
    """
    cache = FplCache(settings)
    cache.sync()
    index, first_year = cache.index(), int(season[:4])
    in_season = index[index.time.between(datetime(first_year, 7, 1, tzinfo=UTC), datetime(first_year + 1, 6, 30, tzinfo=UTC))]

    latest_path = in_season.path.iloc[-1]
    latest = cache.read([latest_path])[latest_path]
    events = events_frame(latest, season)
    past = events[events.deadline < datetime.now(UTC)].sort_values("deadline")
    chosen = pd.merge_asof(past, in_season, left_on="deadline", right_on="time", allow_exact_matches=False).dropna(subset="path")
    snapshots = cache.read(chosen.path.to_list())
    for row in chosen.itertuples():
        replace_rows(con, "state", state_frame(snapshots[row.path], season, row.gw, snapshot_time=row.time), season=season, gw=row.gw)

    if with_metadata:
        for table, frame in (("events", events), ("teams", teams_frame(latest, season)), ("rules", rules_frame(latest, season))):
            replace_rows(con, table, frame, season=season)

    lead_hours = (chosen.deadline - chosen.time).dt.total_seconds() / 3600
    return {"season": season, "gws": len(chosen), "median_lead_h": lead_hours.median(), "max_lead_h": lead_hours.max()}


def load_vaastav_season(settings: Settings, con, season: str) -> dict:
    """Write `player_fixture`, `player_gw` and `fixtures` for a finished season.

    Needs the `teams` rows for that season (written by load_states_from_fplcache).
    """
    merged, fixtures = (
        pd.read_csv(download(VAASTAV_URL.format(season=season, file=file), settings.cache_dir / "vaastav" / season / Path(file).name))
        for file in ("gws/merged_gw.csv", "fixtures.csv"))
    team_ids = query(con, "select team_id, name from teams where season = ?", [season]).set_index("name").team_id

    player_fixture = pd.DataFrame({
        "season": season, "gw": merged["round"].astype(int), "fixture": merged["fixture"].astype(int),
        "element": merged["element"].astype(int), "position": merged["position"].map(VAASTAV_POSITIONS),
        "team": merged["team"].map(team_ids), **{stat: merged[stat].astype(float) for stat in LIVE_STATS}})
    if player_fixture[["position", "team"]].isna().any().any():
        raise ValueError("Unmapped position or team name in vaastav data; check VAASTAV_POSITIONS and teams.")

    player_gw = (player_fixture.groupby(["season", "gw", "element", "position", "team"], as_index=False)
                 .agg(**{stat: (stat, "sum") for stat in LIVE_STATS}, n_fixtures=("fixture", "count")))
    fixtures = pd.DataFrame({
        "season": season, "fixture_id": fixtures["id"], "gw": fixtures["event"],
        "kickoff": pd.to_datetime(fixtures["kickoff_time"], utc=True), "team_h": fixtures["team_h"], "team_a": fixtures["team_a"],
        "goals_h": fixtures["team_h_score"], "goals_a": fixtures["team_a_score"], "finished": fixtures["finished"].astype(bool)})
    for table, frame in (("player_fixture", player_fixture), ("player_gw", player_gw), ("fixtures", fixtures)):
        replace_rows(con, table, frame, season=season)
    return {"season": season, "player_fixture_rows": len(player_fixture), "player_gw_rows": len(player_gw),
            "fixtures": len(fixtures)}
