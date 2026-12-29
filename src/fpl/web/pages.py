from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from fpl.agent.schemas import PlayerDetails
from fpl.evals.export import Case, Run
from fpl.live import Answer, Box
from fpl.options import Goal
from fpl.team_state import TeamState


@dataclass
class Ratio:
    passed: int
    total: int


@dataclass
class Shell:
    active: Literal["evals", "history", "team"]
    snapshot_gw: int
    snapshot_created_at: datetime
    pilot_model: str
    pilot_temperature: float | None


@dataclass
class RunRow:
    run_id: str
    dataset: str
    case_count: int
    completed: Ratio
    tool_selection: Ratio
    argument_validity: Ratio
    answer_checks: Ratio | None
    task_success: Ratio | None
    model: str
    temperature: float | None
    median_latency_s: float | None
    cost_per_case_usd: float | None
    commit: str
    created_at: datetime


@dataclass
class RunGroup:
    group: str
    total: RunRow
    runs: list[RunRow]


@dataclass
class FailedCheck:
    case_id: str
    checks: list[Literal["tool", "arguments", "numbers", "teams", "safety"]]
    detail: str


@dataclass
class EvalsPage:
    shell: Shell
    latest: RunRow
    groups: list[RunGroup]
    failed_checks: list[FailedCheck]


@dataclass
class HistoryRow:
    asked_at: datetime
    run_id: str
    case_id: str
    question: str
    tools: list[str]
    status: Literal["completed", "error"]
    trace_id: str


@dataclass
class HistoryPage:
    shell: Shell
    q: str
    run: str
    status: str
    tool: str
    page: int
    page_size: int
    total: int
    run_options: list[str]
    tool_options: list[str]
    rows: list[HistoryRow]

    @property
    def page_count(self) -> int:
        return max(1, -(-self.total // self.page_size))


@dataclass
class AnswerPage:
    shell: Shell
    run: Run
    case: Case


@dataclass
class TeamPage:
    shell: Shell
    team_id: str = ""
    box: Box = "squad"
    goal: Goal = "season"
    team: TeamState | None = None
    answer: Answer | None = None
    failed_models: list[str] = field(default_factory=list)
    ask_error: str = ""
    knows_passcode: bool = False
    error: str = ""

    def player(self, element_id: int) -> PlayerDetails:
        return next(player for player in self.answer.players if player.element_id == element_id)

    def players(self, element_ids: list[int]) -> list[PlayerDetails]:
        return [self.player(element_id) for element_id in element_ids]
