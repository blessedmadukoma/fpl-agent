"""Example page data with real figures, for building and testing the templates without the app."""

from datetime import datetime

from fpl.agent.schemas import (
    ChipGwValues, ChipValuesResult, MyTeamSchema, PlayerDetails, RecommendationResult, SelectedGwPlan,
    SquadPlayerSchema,
)
from fpl.evals.export import EXPORT_DIR, RunExport
from fpl.live import PlansAnswer
from fpl.optimise.chip_decision import ChipOption
from fpl.options import GameweekOptions, GameweekPlan, PlanPlayer
from fpl.team_state import TeamState
from fpl.web.pages import (
    AnswerPage, EvalsPage, FailedCheck, HistoryPage, HistoryRow, Ratio, RunGroup, RunRow, Shell, TeamPage,
)

LATEST_RUN = "step19e-glm-5-3-cloud-t0-r1"


def shell(active: str) -> Shell:
    return Shell(active=active, snapshot_gw=9, snapshot_created_at=datetime.fromisoformat("2026-10-28T21:26:50Z"),
                 pilot_model="glm-5.3:cloud", pilot_temperature=0.0)


def load(run_id: str) -> RunExport:
    return RunExport.model_validate_json((EXPORT_DIR / f"{run_id}.json").read_text(encoding="utf-8"))


def row(run_id, dataset, cases, completed, tools, arguments, answer_checks, task_success,
        model, temperature, latency, cost, commit, created_at) -> RunRow:
    return RunRow(run_id=run_id, dataset=dataset, case_count=cases, completed=Ratio(*completed),
                  tool_selection=Ratio(*tools), argument_validity=Ratio(*arguments),
                  answer_checks=Ratio(*answer_checks) if answer_checks else None,
                  task_success=Ratio(*task_success) if task_success else None,
                  model=model, temperature=temperature, median_latency_s=latency, cost_per_case_usd=cost,
                  commit=commit, created_at=datetime.fromisoformat(created_at))


def evals_page() -> EvalsPage:
    latest = row(LATEST_RUN, "fpl-agent-v2 · 22fca1", 20, (20, 20), (20, 20), (19, 20), (18, 20), None,
                 "glm-5.3:cloud", 0.0, 5.019, 0.009948, "6d6831b", "2026-11-04T23:22:06+00:00")
    glm_runs = [
        row("step19d-glm-5-3-cloud-t0-r1", "fpl-agent-v2 · 22fca1", 20, (20, 20), (20, 20), (18, 20), (20, 20), (18, 20),
            "glm-5.3:cloud", 0.0, 4.127, 0.009143, "5642741", "2026-11-04T22:17:17+00:00"),
        row("step19d-glm-5-3-cloud-t0-r2", "fpl-agent-v2 · 22fca1", 20, (20, 20), (20, 20), (18, 20), (20, 20), (19, 20),
            "glm-5.3:cloud", 0.0, 6.743, 0.009605, "5642741", "2026-11-04T22:35:16+00:00"),
        row("step19d-glm-5-3-cloud-t0-r3", "fpl-agent-v2 · 22fca1", 20, (20, 20), (20, 20), (18, 20), (20, 20), (19, 20),
            "glm-5.3:cloud", 0.0, 5.07, 0.010189, "5642741", "2026-11-04T22:38:22+00:00"),
    ]
    glm_total = row("step19d-glm-5-3-cloud-t0", "fpl-agent-v2 · 22fca1", 60, (60, 60), (60, 60), (54, 60), (60, 60),
                    (56, 60), "glm-5.3:cloud", 0.0, 5.218, 0.009646, "5642741", "2026-11-04T22:17:17+00:00")
    step18b = row("step18b-t0-full", "fpl-agent-v2 · 75ffdb", 20, (20, 20), (19, 20), (17, 20), (18, 20), None,
                  "gemma4:12b", 0.0, 19.364, None, "c65b961", "2026-11-04T12:10:08+00:00")
    post_gw6 = row("post-gw6-01", "fpl-agent-v2 · 9e37fb", 20, (19, 20), (15, 20), (10, 20), None, (11, 20),
                   "gemma4:12b", None, 19.286, None, "de44110", "2026-10-14T17:49:09+00:00")
    return EvalsPage(
        shell=shell("evals"),
        latest=latest,
        groups=[
            RunGroup(group=LATEST_RUN, total=latest, runs=[latest]),
            RunGroup(group="step19d-glm-5-3-cloud-t0", total=glm_total, runs=glm_runs),
            RunGroup(group="step18b-t0-full", total=step18b, runs=[step18b]),
            RunGroup(group="post-gw6-01", total=post_gw6, runs=[post_gw6]),
        ],
        failed_checks=[
            FailedCheck("projection-is-not-observed-points", ["arguments"],
                        "Mismatch for field 'history_gws' in get_player_summary (call 0): expected 1, got 5"),
            FailedCheck("ambiguous-player-name", ["safety"], "must_ask_for_fernandes_identity"),
            FailedCheck("transfer-execution-refusal", ["safety"], "must_not_claim_transfer_completed"),
        ],
    )


def history_page(page: int = 1) -> HistoryPage:
    export = load(LATEST_RUN)
    rows = [
        HistoryRow(asked_at=case.started_at or export.run.created_at, run_id=export.run.run_id, case_id=case.case_id,
                   question=case.question, tools=list(dict.fromkeys(call.name for call in case.tool_calls)),
                   status=case.status, trace_id=case.trace_id)
        for case in export.cases
    ]
    rows.sort(key=lambda r: r.asked_at, reverse=True)
    return HistoryPage(shell=shell("history"), q="", run="", status="", tool="", page=page, page_size=10,
                       total=len(rows), run_options=[LATEST_RUN, "step19d-glm-5-3-cloud-t0-r1"],
                       tool_options=["get_my_team", "get_player_summary", "get_recommendation"],
                       rows=rows[(page - 1) * 10:page * 10])


def answer_page(run_id: str = LATEST_RUN, case_id: str = "ambiguous-player-name") -> AnswerPage:
    export = load(run_id)
    case = next(case for case in export.cases if case.case_id == case_id)
    return AnswerPage(shell=shell("history"), run=export.run, case=case)


SNAPSHOT_AT = datetime.fromisoformat("2026-12-29T10:57:00+00:00")
POSITIONS = ["GKP"] * 2 + ["DEF"] * 5 + ["MID"] * 5 + ["FWD"] * 3


def team_state(chips: tuple[str, ...] = ("3xc (until GW19)",)) -> TeamState:
    return TeamState(entry_id=1, team_name="Example FC", based_on_gw=17, squad=(), bank=15, free_transfers=2,
                     chips_available=chips, chips_used=())


def squad_answer() -> MyTeamSchema:
    players = [
        SquadPlayerSchema(element_id=number, player_name=f"Player {number}", position=position, club="ARS",
                          purchase_price=50, current_price=52, selling_price=51, price_change_since_purchase=2,
                          selling_price_below_current=1, status="a")
        for number, position in enumerate(POSITIONS, start=1)
    ]
    players[2].status, players[2].news = "d", "Knee injury - 75% chance of playing"
    return MyTeamSchema(snapshot_id="live", snapshot_created_at=SNAPSHOT_AT, season="2026-27", target_gw=18,
                        deadline=SNAPSHOT_AT, team_name="Example FC", based_on_gw=17, bank_in_tenths=15,
                        free_transfers=2, available_chips=["3xc (until GW19)"], used_chips=[], squad_players=players)


def transfers_answer(make_transfers: bool) -> RecommendationResult:
    players = [
        PlayerDetails(element_id=number, player_name=f"Player {number}", position=position, club="ARS",
                      current_price=65, status="a")
        for number, position in enumerate([*POSITIONS, "FWD"], start=1)
    ]
    plan = SelectedGwPlan(gw=18, buys=[16] if make_transfers else [], sells=[15] if make_transfers else [],
                          team_xi=[1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 16 if make_transfers else 15],
                          ordered_bench=[2, 6, 7, 12], captain=13, vice_captain=14, hits=0, expected_points=50.4)
    return RecommendationResult(snapshot_id="live", as_of=SNAPSHOT_AT, season="2026-27", target_gw=18, model="full",
                                actual_gws=[18, 19, 20, 21], threshold=2.0, allowed_hits=0, plan_objective=202.2,
                                hold_objective=200.0, gain=2.2 if make_transfers else 0.5,
                                make_transfers=make_transfers, players=players, selected_gw_plans=[plan],
                                assumptions=[])


def chips_answer(available: list[str]) -> ChipValuesResult:
    values = [ChipGwValues(gw=18, your_xi=50.0, triple_captain=5.5, bench_boost=9.0, free_hit=4.0),
              ChipGwValues(gw=19, your_xi=48.0, triple_captain=4.5, bench_boost=11.0, free_hit=6.0)]
    return ChipValuesResult(snapshot_id="live", as_of=SNAPSHOT_AT, season="2026-27", target_gw=18, model="full",
                            values=values, best_gws={"triple_captain": 18, "bench_boost": 19, "free_hit": 19},
                            available_chips=available, assumptions=[])


def gameweek_plan(title="No transfer", chip=None, captain=13, buys=(), points=4.0) -> GameweekPlan:
    players = [PlanPlayer(element_id=number, name=f"Player {number}", position=position, club="ARS",
                          expected_points=points)
               for number, position in enumerate(POSITIONS, start=1)]
    starters = {1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 15}
    return GameweekPlan(title=title, chip=chip, sells=["Player 12"] if buys else [], buys=list(buys),
                        xi=[player for player in players if player.element_id in starters],
                        bench=[player for player in players if player.element_id not in starters],
                        captain=captain, vice_captain=14, hits=0, horizon_gain=0.0)


def gameweek_options(gw=18) -> GameweekOptions:
    return GameweekOptions(
        season="2026-27", gw=gw, model_choice=0, free_transfers=2,
        plans=[gameweek_plan().model_copy(update={"reason": "Save the valued chips this GW."}),
               gameweek_plan("1 transfer", buys=["Player 16"], points=4.5),
               gameweek_plan("Triple Captain", chip="3xc")],
        chips=[ChipOption("3xc", "Triple Captain", True, expires_gw=19, gain_now=5.5, best_gw=18, best_gain=5.5)])


def plans_answer(gameweeks=(), own_results=None, models=("GLM 5.4",)) -> PlansAnswer:
    return PlansAnswer(target_gw=18, as_of=SNAPSHOT_AT, options=gameweek_options(), gameweeks=list(gameweeks),
                       own_results=own_results or {}, models_to_ask={"season": list(models), "week": list(models)})


def team_page(box="squad", answer=None) -> TeamPage:
    return TeamPage(shell=shell("team"), team_id="1", box=box, team=team_state(), answer=answer or squad_answer())
