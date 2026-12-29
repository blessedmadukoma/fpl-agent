import json
from pathlib import Path


def load_cases(evals_json: Path) -> list[dict]:
    return [json.loads(line) for line in evals_json.read_text(encoding="utf-8").splitlines() if line.strip()]
