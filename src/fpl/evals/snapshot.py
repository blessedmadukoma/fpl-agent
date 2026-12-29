"""Freeze the database, the team and the raw responses of one moment, so that an evaluation can be repeated."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from fpl.config import PROJECT_ROOT, Settings
from fpl.context import GwContext
from fpl.storage import connect_path
from fpl.team_state import SquadPlayer, TeamState

REQUIRED_TABLES = {"events", "fixtures", "odds", "player_gw", "rules", "state", "teams"}
RAW_RESPONSE_SCOPE = {
    "description": "Responses written by one FplClient during update_current and current_team for this freeze",
    "includes": ["bootstrap-static", "fixtures", "finished-GW live data", "entry", "entry history", "entry transfers",
                 "entry picks", "element summaries when required"],
    "excludes": ["historical fplcache and vaastav inputs", "odds downloaded before this freeze",
                 "raw inputs from earlier database loads"],
}


def as_utc_timestamp(value) -> pd.Timestamp:
    timestamp = pd.Timestamp(value)
    return timestamp.tz_localize("UTC") if timestamp.tzinfo is None else timestamp.tz_convert("UTC")


def git_metadata() -> dict:
    def git(*arguments: str) -> str:
        return subprocess.run(["git", *arguments], cwd=PROJECT_ROOT, capture_output=True, text=True, check=True).stdout.strip()
    try:
        return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain"))}
    except (FileNotFoundError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def calculate_file_sha256(file_path: Path) -> str:
    with file_path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def file_metadata(file_path: Path) -> dict:
    return {"filename": file_path.name, "size_bytes": file_path.stat().st_size, "sha256": calculate_file_sha256(file_path)}


def _write_json(target: Path, payload: dict) -> None:
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def write_team_json(target: Path, snapshot_id: str, team: TeamState, player_names: Mapping[int, str]) -> None:
    if missing := sorted(set(team.elements) - set(player_names)):
        raise ValueError(f"Player names are missing for squad elements: {', '.join(map(str, missing))}")
    squad = [{**asdict(player), "name": str(player_names[player.element])} for player in team.squad]
    _write_json(target, {**asdict(team), "schema_version": 1, "snapshot_id": snapshot_id, "squad": squad})


def read_team_json(source: Path) -> tuple[dict, TeamState]:
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Invalid team JSON: {source}") from exc
    try:
        if payload["schema_version"] != 1:
            raise ValueError(f"Unsupported team schema version: {payload['schema_version']}")
        numbers = {name: int(payload[name]) for name in ("entry_id", "based_on_gw", "bank", "free_transfers")}
        chips = {name: tuple(map(str, payload[name])) for name in ("chips_available", "chips_used")}
        squad = tuple(SquadPlayer(int(player["element"]), int(player["purchase_price"]), int(player["selling_price"]))
                      for player in payload["squad"])
        str(payload["snapshot_id"])
        return payload, TeamState(team_name=str(payload["team_name"]), squad=squad, **numbers, **chips)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid team schema: {source}") from exc


def read_manifest(snapshot_dir: Path) -> dict:
    manifest_path = snapshot_dir / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"Snapshot is missing manifest.json: {snapshot_dir}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid manifest JSON: {manifest_path}") from exc
    if manifest.get("schema_version") != 1:
        raise ValueError(f"Unsupported manifest schema version: {manifest.get('schema_version')}")
    return manifest


def copy_raw_responses(raw_paths: Iterable[Path], source_root: Path, destination_root: Path) -> list[dict]:
    source_root = source_root.resolve()
    destination_root.mkdir()
    copied_files = []
    for source in sorted({Path(path).resolve() for path in raw_paths}):
        if not source.is_file():
            raise FileNotFoundError(f"Raw response not found: {source}")
        if not source.is_relative_to(source_root):
            raise ValueError(f"Raw response is outside the configured raw directory: {source}")
        relative_path = source.relative_to(source_root)
        destination = destination_root / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        copied_files.append({**file_metadata(destination), "path": str(Path("raw") / relative_path)})
    return copied_files


def inspect_database(database_path: Path, *, season: str, gw: int, deadline, team: TeamState) -> dict:
    """Check that the database holds this gameweek and this squad, then count its rows."""
    with connect_path(database_path, read_only=True) as con:
        columns = dict(con.execute("""
            select table_name, list(column_name)
            from information_schema.columns join information_schema.tables using (table_schema, table_name)
            where table_schema = 'main' and table_type = 'BASE TABLE'
            group by table_name order by table_name""").fetchall())
        if missing := sorted(REQUIRED_TABLES - set(columns)):
            raise ValueError(f"Snapshot database is missing required tables: {', '.join(missing)}")

        statistics = {}
        for table, names in columns.items():
            quoted = '"' + table.replace('"', '""') + '"'
            statistics[table] = {"row_count": con.execute(f"select count(*) from {quoted}").fetchone()[0]}
            if "season" in names:
                seasons = con.execute(f"select distinct season from {quoted} order by season").fetchall()
                statistics[table]["seasons"] = [row[0] for row in seasons]
            if "gw" in names:
                last_gw = con.execute(f"select max(gw) from {quoted}").fetchone()[0]
                statistics[table]["max_gw"] = None if last_gw is None else int(last_gw)

        event = con.execute("select cast(deadline as varchar) from events where season = ? and gw = ?", [season, gw]).fetchone()
        if event is None:
            raise ValueError(f"Snapshot database has no event for {season} GW{gw}")
        stored, expected = as_utc_timestamp(event[0]), as_utc_timestamp(deadline)
        if stored != expected:
            raise ValueError("Snapshot database deadline does not match the frozen context: "
                             f"{stored.isoformat()} != {expected.isoformat()}")

        rows = con.execute("select element from state where season = ? and gw = ?", [season, gw]).fetchall()
        elements = {int(row[0]) for row in rows}
        if not elements:
            raise ValueError(f"Snapshot database has no state rows for {season} GW{gw}")
        if missing := sorted(set(team.elements) - elements):
            raise ValueError(f"Snapshot database state is missing squad elements: {', '.join(map(str, missing))}")

    return {"season": season, "gw": int(gw), "deadline": stored.isoformat(), "state_row_count": len(elements),
            "squad_element_count": len(team.elements), "tables": statistics}


def _validate_file(path: Path, expected: dict) -> None:
    if not path.is_file():
        raise ValueError(f"Snapshot file is missing: {path}")
    for field, label in (("size_bytes", "size"), ("sha256", "hash")):
        if file_metadata(path)[field] != expected.get(field):
            raise ValueError(f"Snapshot file {label} does not match manifest: {path}")


def validate_snapshot(snapshot_dir: Path) -> dict:
    snapshot_dir = snapshot_dir.resolve()
    paths = {"database": snapshot_dir / "fpl.duckdb", "team": snapshot_dir / "team.json"}
    for path in (*paths.values(), snapshot_dir / "manifest.json"):
        if not path.is_file():
            raise ValueError(f"Snapshot file is missing: {path}")

    manifest = read_manifest(snapshot_dir)
    try:
        files, refresh, deadline = manifest["files"], manifest["refresh"], manifest["deadline"]
        expected_files = {name: files[name] for name in ("database", "team", "raw")}
        snapshot_id, season, gw = str(manifest["snapshot_id"]), str(manifest["season"]), int(manifest["gw"])
        refreshed = str(refresh["season"]), int(refresh["next_gw"]), refresh["next_deadline"]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Invalid manifest schema: {snapshot_dir / 'manifest.json'}") from exc

    if refreshed[0] != season:
        raise ValueError("Refresh season does not match manifest season")
    if refreshed[1] != gw:
        raise ValueError("Refresh next GW does not match manifest GW")
    if as_utc_timestamp(refreshed[2]) != as_utc_timestamp(deadline):
        raise ValueError("Refresh deadline does not match manifest deadline")

    for name, path in paths.items():
        if expected_files[name].get("filename") != path.name:
            raise ValueError(f"Manifest {name} filename must be {path.name}")
    for name, path in paths.items():
        _validate_file(path, expected_files[name])
    for expected in expected_files["raw"]:
        try:
            raw_path = (snapshot_dir / str(expected["path"])).resolve()
        except (KeyError, TypeError) as exc:
            raise ValueError(f"Invalid raw-file manifest entry: {expected}") from exc
        if not raw_path.is_relative_to(snapshot_dir):
            raise ValueError(f"Snapshot manifest path escapes its directory: {expected['path']}")
        _validate_file(raw_path, expected)

    payload, team = read_team_json(paths["team"])
    if str(payload["snapshot_id"]) != snapshot_id:
        raise ValueError("team.json snapshot ID does not match manifest")
    if inspect_database(paths["database"], season=season, gw=gw, deadline=deadline, team=team) != manifest.get("database"):
        raise ValueError("Database inspection does not match manifest")

    raw_count = len(expected_files["raw"])
    return {"status": "valid", "snapshot_id": snapshot_id, "season": season, "gw": gw,
            "checked_file_count": 2 + raw_count, "raw_file_count": raw_count}


def create_snapshot(ctx: GwContext, settings: Settings, name: str, team: TeamState, update_summary: dict,
                    raw_paths: Iterable[Path] = ()) -> dict:
    """Build the snapshot in a temporary folder and validate it, so that a failure leaves nothing behind."""
    if not name or Path(name).name != name or name in {".", ".."}:
        raise ValueError("Snapshot name must be one non-empty path segment")
    if missing := {"element", "web_name"} - set(ctx.state.columns):
        raise ValueError(f"Frozen state is missing player-name columns: {', '.join(sorted(missing))}")

    created_at, git = datetime.now(UTC), git_metadata()
    git_label = (git["commit"][:8] if git["commit"] else "no-git") + ("-dirty" if git["dirty"] else "")
    snapshot_id = f"{created_at:%Y%m%d_%H%M%S}_{name}_{git_label}"
    base_dir = settings.data_dir / "evals" / "snapshots"
    temp_dir, final_dir = base_dir / f"tmp_{snapshot_id}", base_dir / snapshot_id
    if final_dir.exists():
        raise FileExistsError(f"Snapshot already exists: {final_dir}")
    temp_dir.mkdir(parents=True)

    try:
        database_path, team_path, manifest_path = (temp_dir / file for file in ("fpl.duckdb", "team.json", "manifest.json"))
        if not settings.db_path.is_file():
            raise FileNotFoundError(f"Database not found: {settings.db_path}")
        shutil.copy2(settings.db_path, database_path)
        write_team_json(team_path, snapshot_id, team, dict(zip(ctx.state.element, ctx.state.web_name)))
        raw_files = copy_raw_responses(raw_paths, settings.raw_dir, temp_dir / "raw")
        inspection = inspect_database(database_path, season=ctx.season, gw=ctx.gw, deadline=ctx.deadline, team=team)
        files = {"database": file_metadata(database_path), "team": file_metadata(team_path), "raw": raw_files}
        _write_json(manifest_path, {
            "schema_version": 1, "snapshot_id": snapshot_id, "name": name, "created_at": created_at.isoformat(),
            "season": ctx.season, "gw": int(ctx.gw), "deadline": as_utc_timestamp(ctx.deadline).isoformat(),
            "git": git, "files": files, "database": inspection,
            "configuration": {field: getattr(settings, field) for field in ("current_season", "history_season", "fpl_base_url")},
            "refresh": {
                "operation": "update_current", "season": update_summary["season"],
                "finished_gws": [int(gw) for gw in update_summary["finished_gws"]],
                **{field: int(update_summary[field]) for field in ("players", "player_gw_rows", "next_gw")},
                "next_deadline": as_utc_timestamp(update_summary["next_deadline"]).isoformat()},
            "raw_response_scope": RAW_RESPONSE_SCOPE})
        manifest_file = file_metadata(manifest_path)
        validation = validate_snapshot(temp_dir)
        temp_dir.rename(final_dir)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise

    return {"snapshot_id": snapshot_id, "final_path": str(final_dir), "season": ctx.season, "gw": int(ctx.gw), "git": git,
            "database_file": files["database"], "database_inspection": inspection, "team_file": files["team"],
            "manifest_file": manifest_file, "raw_files": raw_files, "raw_file_count": len(raw_files),
            "validation_result": validation}
