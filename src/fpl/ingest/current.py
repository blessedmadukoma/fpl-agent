"""Load the current season from the live FPL API into DuckDB."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pandas as pd

from fpl.config import Settings
from fpl.fplapi import FplClient
from fpl.storage import replace_rows

POSITIONS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}

LIVE_STATS = [
    "minutes", "starts", "total_points", "goals_scored", "assists", "clean_sheets",
    "goals_conceded", "saves", "bonus", "bps", "defensive_contribution",
    "expected_goals", "expected_assists", "expected_goals_conceded",
    "yellow_cards", "red_cards", "own_goals", "penalties_saved", "penalties_missed",
]


def update_current(client: FplClient, con) -> dict:
    """Fetch bootstrap, fixtures and every finished GW; write them for CURRENT_SEASON."""
    boot, season = client.bootstrap(), Settings.current_season
    events, players = events_frame(boot, season), players_frame(boot, season)
    finished = events.gw[events.finished].tolist()
    following = events[~events.finished].sort_values("gw").iloc[0]
    next_gw = int(following.gw)
    player_gw = pd.concat([player_gw_frame(client.live(gw), gw, players, season) for gw in finished])

    for table, frame in {"events": events, "teams": teams_frame(boot, season), "fixtures": fixtures_frame(client.fixtures(), season),
                         "player_gw": player_gw, "rules": rules_frame(boot, season)}.items():
        replace_rows(con, table, frame, season=season)
    replace_rows(con, "state", state_frame(boot, season, next_gw, datetime.now(UTC)), season=season, gw=next_gw)
    return {"season": season, "players": len(players), "finished_gws": finished, "player_gw_rows": len(player_gw),
            "next_gw": next_gw, "next_deadline": following.deadline}


def rules_frame(boot: dict, season: str) -> pd.DataFrame:
    return pd.DataFrame([{"season": season, "game_config": json.dumps(boot["game_config"])}])


def events_frame(boot: dict, season: str) -> pd.DataFrame:
    return pd.DataFrame({"season": season, "gw": event["id"], "deadline": pd.Timestamp(event["deadline_time"]),
                         "finished": bool(event["finished"])} for event in boot["events"])


def teams_frame(boot: dict, season: str) -> pd.DataFrame:
    return pd.DataFrame({"season": season, "team_id": team["id"], "name": team["name"], "short_name": team["short_name"]}
                        for team in boot["teams"])


def fixtures_frame(fixtures: list[dict], season: str) -> pd.DataFrame:
    return pd.DataFrame({
        "season": season, "fixture_id": match["id"], "gw": match["event"],
        "kickoff": pd.Timestamp(match["kickoff_time"]) if match["kickoff_time"] else pd.NaT,
        "team_h": match["team_h"], "team_a": match["team_a"], "goals_h": match["team_h_score"], "goals_a": match["team_a_score"],
        "finished": bool(match["finished"])} for match in fixtures)


def players_frame(boot: dict, season: str) -> pd.DataFrame:
    """Current snapshot of every player (prices, status, flags)."""
    return pd.DataFrame({
        "season": season, "element": p["id"], "code": p["code"], "web_name": p["web_name"], "team": p["team"],
        "position": POSITIONS[p["element_type"]], "now_cost": p["now_cost"], "cost_change_start": p["cost_change_start"],
        "status": p["status"], "chance": p["chance_of_playing_next_round"], "news": p["news"],
        "news_added": pd.Timestamp(p["news_added"]) if p.get("news_added") else pd.NaT,
        "ep_next": float(p["ep_next"] or 0), "form": float(p["form"] or 0), "ppg": float(p["points_per_game"] or 0),
        "selected": float(p["selected_by_percent"] or 0), "penalties_order": p.get("penalties_order"),
        "loan_ineligible_gws": ",".join(str(risk["gameweek"]) for risk in p.get("scout_risks") or []
                                        if risk.get("property") == "loan_ineligible"),
    } for p in boot["elements"])


def state_frame(boot: dict, season: str, gw: int, snapshot_time) -> pd.DataFrame:
    """Pre-deadline state for one GW: the inputs a projection may use for that GW. Crucial as this is what a model may use for a GW"""
    state = players_frame(boot, season)
    state.insert(1, "gw", gw)
    return state.assign(snapshot_time=pd.Timestamp(snapshot_time))


def player_gw_frame(live: dict, gw: int, players: pd.DataFrame, season: str) -> pd.DataFrame:
    """One row per player per finished GW, with GW-total stats."""
    rows = pd.DataFrame({
        "season": season, "gw": gw, "element": element["id"], "n_fixtures": len(element["explain"]),
        **{key: float(element["stats"][key]) for key in LIVE_STATS}} for element in live["elements"] if element["explain"])
    return rows.merge(players[["element", "position", "team"]], on="element", how="left")
