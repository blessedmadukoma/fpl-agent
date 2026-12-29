from contextlib import contextmanager
from pathlib import Path

from fpl.agent import tools
from fpl.agent.schemas import (
    ChipValuesInput, ComparePlayersInput, FixtureOutlookInput, HistoricalLeadersInput, MyTeamInput, PlayerSummaryInput,
    RecommendationInput,
)
from fpl.evals.snapshot import read_manifest, read_team_json, validate_snapshot
from fpl.storage import connect_path

TOOL_REGISTRY = {
    "get_my_team": (MyTeamInput, tools.get_my_team),
    "get_player_summary": (PlayerSummaryInput, tools.get_player_summary),
    "compare_players": (ComparePlayersInput, tools.compare_players),
    "get_fixture_outlook": (FixtureOutlookInput, tools.get_fixture_outlook),
    "get_chip_values": (ChipValuesInput, tools.get_chip_values),
    "get_historical_leaders": (HistoricalLeadersInput, tools.get_historical_leaders),
    "get_recommendation": (RecommendationInput, tools.get_recommendation),
}


@contextmanager
def open_snapshot(snapshot_dir: Path):
    """Yield loaded frozen resources and close the read-only connection on exit."""
    snapshot_dir = Path(snapshot_dir)
    validate_snapshot(snapshot_dir)
    _, team = read_team_json(snapshot_dir / "team.json")
    with connect_path(snapshot_dir / "fpl.duckdb", read_only=True) as con:
        yield {"manifest": read_manifest(snapshot_dir), "team": team}, con


def run_tool(snapshot_dir: Path, tool_name: str, arguments: dict | None = None):
    """Validate arguments and invoke only a registered tool on the chosen snapshot."""
    if tool_name not in TOOL_REGISTRY:
        raise ValueError(f"Unknown or unimplemented tool: {tool_name}")
    schema, function = TOOL_REGISTRY[tool_name]
    request = schema.model_validate(arguments or {})
    with open_snapshot(snapshot_dir) as (snapshot_context, con):
        return function(snapshot_context, con, request)


def tool_definitions() -> list[dict]:
    """The names, descriptions and argument schemas that the model sees."""
    return [{"type": "function", "function": {
        "name": name, "description": function.__doc__.strip(), "parameters": schema.model_json_schema()}}
        for name, (schema, function) in TOOL_REGISTRY.items()]
