from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from fpl.evals.export import Case, Run
from fpl.live import TeamView
from fpl.news import PlayerNews
from fpl.options import Goal
from fpl.plans import LiveChoice
from fpl.visits import TeamVisits

Tab = Literal["evals", "history", "team", "teams"]


@dataclass
class Ratio:
    passed: int
    total: int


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
class LiveScore:
    """How the choices of one model did in real gameweeks, for one goal."""

    name: str
    choices: int
    finished: int
    expected: float
    actual: float | None
    against_projection: float | None


@dataclass
class ModelScore:
    name: str
    row: RunRow


@dataclass
class EvalsPage:
    live: dict[Goal, list[LiveScore]]
    models: list[ModelScore]
    latest: RunRow
    groups: list[RunGroup]
    failed_checks: list[FailedCheck]
    active: Tab = "evals"


@dataclass
class LivePage:
    choices: list[LiveChoice]
    active: Tab = "history"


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
    active: Tab = "history"

    @property
    def page_count(self) -> int:
        return max(1, -(-self.total // self.page_size))


@dataclass
class AnswerPage:
    run: Run
    case: Case
    active: Tab = "history"


@dataclass
class TeamPage:
    team_id: str = ""
    last_team: str = ""
    goal: Goal = "season"
    view: TeamView | None = None
    loading: bool = False
    news: dict[int, list[PlayerNews]] = field(default_factory=dict)
    news_check: tuple[int, datetime] | None = None
    failed_models: list[str] = field(default_factory=list)
    ask_error: str = ""
    knows_passcode: bool = False
    error: str = ""
    active: Tab = "team"


@dataclass
class OwnerPage:
    """Who opened a team page, and what the models chose for each team."""

    teams: list[tuple[TeamVisits, list[LiveChoice]]] = field(default_factory=list)
    signed_in: bool = False
    error: str = ""
    active: Tab = "teams"
