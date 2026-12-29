"""Run cases, score them and save the records."""

import json
from collections.abc import Iterable
from pathlib import Path

from fpl.agent.loop import agent_loop
from fpl.config import Settings
from fpl.evals.scorers import score_arguments, score_numbers, score_safety, score_teams, score_tool_selection

SNAPSHOT_ROOT = Path("data/evals/snapshots")
SCORERS = {
    "tool_selection": score_tool_selection, "argument_validity": score_arguments, "numbers_validity": score_numbers,
    "teams_validity": score_teams, "safety_validity": score_safety,
}


def run_case(settings: Settings, case: dict, snapshot_root: Path = SNAPSHOT_ROOT, run_id: str | None = None) -> dict:
    """Record one agent answer or failure, including its tool calls."""
    trace_context = {"trace_id": None}
    record = {"case_id": case["id"], "run_id": run_id, "trace_id": None, "snapshot_id": case["snapshot_id"],
              "input": case["input"], "answer": None, "status": "completed", "tool_calls": []}
    try:
        record["answer"] = agent_loop(
            settings, case["input"], snapshot_root / case["snapshot_id"], tool_calls=record["tool_calls"],
            run_id=run_id, case_id=case["id"], trace_context=trace_context)
    except Exception as error:
        record |= {"status": "error", "error_type": type(error).__name__}
    return record | trace_context


def run_cases(settings: Settings, cases: list[dict], output_path: Path, snapshot_root: Path = SNAPSHOT_ROOT,
              run_id: str | None = None) -> None:
    """Run each case and save it before starting the next case."""
    save_results((run_case(settings, case, snapshot_root=snapshot_root, run_id=run_id) for case in cases), output_path)


def score_results(cases: list[dict], saved_results: list[dict]) -> list[dict]:
    """Score a complete saved run using matching case and snapshot IDs."""
    expected = sorted((case["id"], case["snapshot_id"]) for case in cases)
    saved = sorted((result["case_id"], result["snapshot_id"]) for result in saved_results)
    if expected != saved or len(set(expected)) != len(expected):
        raise ValueError("The saved run must have exactly one result for each case ID and its snapshot ID")
    case_by_id = {case["id"]: case for case in cases}
    return [{**result, "scores": {name: scorer(case_by_id[result["case_id"]], result) for name, scorer in SCORERS.items()}}
            for result in saved_results]


def save_results(scored_records: Iterable[dict], output_path: Path) -> None:
    """Write JSONL records to a new file without overwriting old results."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open(mode="x", encoding="utf-8") as output:
        for record in scored_records:
            output.write(json.dumps(record, ensure_ascii=False) + "\n")
            output.flush()
