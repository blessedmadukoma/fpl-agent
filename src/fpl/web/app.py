import hmac
import math
import os
import re
import statistics
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, get_args
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Path as PathParameter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from prometheus_client import Histogram, start_http_server
from starlette.datastructures import State

from fpl.config import load_settings
from fpl.evals.export import EXPORT_DIR, RunExport
from fpl.fplapi import FplUnavailable
from fpl.live import LiveError, LiveTeams
from fpl.options import Goal
from fpl.plans import PROJECTION_MODEL, LiveChoice
from fpl.visits import Visits
from fpl.web.pages import (
    AnswerPage,
    EvalsPage,
    FailedCheck,
    HistoryPage,
    HistoryRow,
    LivePage,
    LiveScore,
    ModelScore,
    OwnerPage,
    Ratio,
    RunGroup,
    RunRow,
    TeamPage,
)
from fpl.web.templating import STATIC_DIR, VERSION, templates

CSP = "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
HSTS = "max-age=31536000; includeSubDomains"
READ_METHODS = ["GET", "HEAD"]
DEPLOY_REQUEST = Path("/var/lib/fpl-agent/deploy-requested")
MAX_WEBHOOK_BYTES = 1_000_000
MAX_FORM_BYTES = 1_000
PASSCODE_COOKIE = "ask_passcode"
OWNER_COOKIE = "owner_passcode"
TEAM_COOKIE = "team"
COOKIE_S = 90 * 24 * 60 * 60

EXPORTS = [RunExport.model_validate_json(path.read_text(
    encoding="utf-8")) for path in EXPORT_DIR.glob("*.json")]
CASES = {(export.run.run_id, case.case_id): (export.run, case)
         for export in EXPORTS for case in export.cases}
LATEST = max((export for export in EXPORTS if len(export.cases)
             == 20), key=lambda export: export.run.created_at)
RUN_IDS = [export.run.run_id for export in sorted(
    EXPORTS, key=lambda export: export.run.created_at, reverse=True)]
TOOLS = sorted({call.name for _, case in CASES.values()
               for call in case.tool_calls})
PAGE_SIZE = 10
CHOICES_SHOWN = 60
MODEL_NAMES = {
    "deepseek-v4.1-flash:cloud": "DeepSeek V4.1 Flash", "gemma4:12b": "Gemma 4 12B (on a laptop)",
    "gemma4:cloud": "Gemma 4", "glm-5.3:cloud": "GLM 5.3", "gpt-oss:120b-cloud": "GPT-OSS 120B",
    "kimi-k3:cloud": "Kimi K3", "minimax-m3.1-flash:cloud": "MiniMax M3.1 Flash",
}
CHECK_LABELS = {"tool_selection": "tool", "argument_validity": "arguments", "numbers_validity": "numbers",
                "teams_validity": "teams", "safety_validity": "safety"}
ANSWER_CHECKS = ("numbers_validity", "teams_validity", "safety_validity")

EntryId = Annotated[int, PathParameter(ge=1, le=99_999_999)]
TEAM_ANSWER_SECONDS = Histogram(
    "fpl_team_answer_seconds", "Time to answer the team page", ["action", "result"],
    buckets=(0.1, 1, 5, 10, 20, 40, 80, 160))
TEAM_ID = re.compile(r"\s*(?:\S*/entry/)?(\d{1,8})(?:/\S*)?\s*")
ACCOUNT_CODE = re.compile(r"\s*[0-9a-f-]*[a-f][0-9a-f-]*\s*")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    app.state.live = LiveTeams(settings)
    app.state.visits = Visits(settings.data_dir / "visits.sqlite")
    app.state.owner_passcode = settings.owner_passcode
    threading.Thread(target=app.state.live.run, daemon=True).start()
    if metrics_port := os.getenv("METRICS_PORT"):
        start_http_server(int(metrics_port))
    yield


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def reload_old_tabs(request: Request, call_next):
    """The menu swaps only the content, so a tab from before a release would keep the old stylesheet."""
    if "HX-Boosted" in request.headers and request.method == "GET" and request.headers.get("X-Version") != VERSION:
        return Response(headers={"HX-Redirect": str(request.url.replace(scheme="", netloc=""))})
    return await call_next(request)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = CSP
    response.headers["Strict-Transport-Security"] = HSTS
    return response


def wants_fragment(request: Request) -> bool:
    """htmx also loads whole pages: for a normal link, and when the visitor goes back."""
    headers = request.headers
    return "HX-Request" in headers and "HX-Boosted" not in headers and "HX-History-Restore-Request" not in headers


@app.api_route("/", methods=READ_METHODS)
def home(request: Request):
    """The start page, also for a visitor whose team is known."""
    return team_response(request, TeamPage(last_team=request.cookies.get(TEAM_COOKIE, "")), "team.html")


@app.api_route("/healthz", methods=READ_METHODS, response_class=PlainTextResponse)
def healthz():
    return "ok"


async def read_body(request: Request, limit: int) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise HTTPException(status_code=413)
    return bytes(body)


@app.post("/deploy")
async def request_deploy(request: Request):
    """Ask the server to look for a new commit on main, when GitHub signed the request."""
    secret = os.getenv("DEPLOY_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(status_code=503)

    body = await read_body(request, MAX_WEBHOOK_BYTES)
    expected = f"sha256={hmac.digest(secret.encode(), body, 'sha256').hex()}"
    signature = request.headers.get("X-Hub-Signature-256", "")
    if not hmac.compare_digest(expected.encode(), signature.encode()):
        raise HTTPException(status_code=403)

    DEPLOY_REQUEST.touch()
    return Response(status_code=202)


@app.api_route("/answers/{run_id}/{case_id}", methods=READ_METHODS)
def answer(request: Request, run_id: str, case_id: str):
    if (run_id, case_id) not in CASES:
        raise HTTPException(status_code=404)
    run, case = CASES[run_id, case_id]
    page = AnswerPage(run=run, case=case)
    return templates.TemplateResponse(request, "answer.html", {"page": page})


@app.api_route("/history", methods=READ_METHODS)
def history(request: Request):
    page = LivePage(choices=request.app.state.live.choices[:CHOICES_SHOWN])
    return templates.TemplateResponse(request, "history.html", {"page": page})


@app.api_route("/history/tests", methods=READ_METHODS)
def test_questions(request: Request, q: str = "", run: str = "", status: str = "", tool: str = "", page: int = 1):
    rows = []
    for case_run, case in CASES.values():
        tools = list(dict.fromkeys(call.name for call in case.tool_calls))
        if (q.lower() in case.question.lower()
                and (not run or case_run.run_id == run)
                and (not status or case.status == status)
                and (not tool or tool in tools)):
            rows.append(HistoryRow(asked_at=case.started_at or case_run.created_at, run_id=case_run.run_id,
                                   case_id=case.case_id, question=case.question, tools=tools,
                                   status=case.status, trace_id=case.trace_id))
    rows.sort(key=lambda row: row.asked_at, reverse=True)

    page_count = max(1, math.ceil(len(rows) / PAGE_SIZE))
    page = min(max(page, 1), page_count)
    history_page = HistoryPage(
        q=q, run=run, status=status, tool=tool, page=page, page_size=PAGE_SIZE,
        total=len(rows), run_options=RUN_IDS, tool_options=TOOLS,
        rows=rows[(page - 1) * PAGE_SIZE:page * PAGE_SIZE],
    )

    template = "tests_results.html" if wants_fragment(request) else "tests.html"
    response = templates.TemplateResponse(
        request, template, {"page": history_page})
    response.headers["Vary"] = "HX-Request"
    return response


@app.api_route("/team", methods=READ_METHODS)
def team(request: Request, id: str = ""):
    """Send the visitor to the address of the team: the one in the form, or the last one in this browser."""
    team_id = id or request.cookies.get(TEAM_COOKIE, "")
    if match := TEAM_ID.fullmatch(team_id):
        return RedirectResponse(f"/team/{int(match[1])}", status_code=303)
    page = TeamPage(team_id=id)
    if ACCOUNT_CODE.fullmatch(id):
        page.error = (f"{id.strip()} is not a team number. FPL has no public way to find a team from this code. "
                      "Your team number has only digits.")
    elif id:
        page.error = "Enter the number of your team, or paste the link to your Points page."
    return team_response(request, page, "team.html")


@app.api_route("/team/{entry_id}", methods=READ_METHODS)
def team_page(request: Request, entry_id: EntryId, goal: Goal = "season"):
    """Show a prepared view at once. A new team gets a page that asks for its calculation."""
    page = TeamPage(team_id=str(entry_id), goal=goal, view=request.app.state.live.ready_view(entry_id))
    page.loading = page.view is None
    if page.view:
        request.app.state.visits.add(entry_id, page.view.team_name, "open")
    return team_response(request, page, "team.html")


@app.api_route("/team/{entry_id}/view", methods=READ_METHODS)
def team_view(request: Request, entry_id: EntryId, goal: Goal = "season"):
    """The part of the page that needs a calculation on the first visit of a team."""
    page = TeamPage(team_id=str(entry_id), goal=goal)
    fill_team_page(page, "open", request.app.state)
    return team_response(request, page, "team_view.html")


@app.post("/team/{entry_id}/models")
async def ask_models(request: Request, entry_id: EntryId, goal: Goal = "season"):
    """Let the language models choose a plan. Only this address can start a model request."""
    passcode = await read_passcode(request, PASSCODE_COOKIE)
    live = request.app.state.live
    page = TeamPage(team_id=str(entry_id), goal=goal)
    await run_in_threadpool(fill_team_page, page, "ask", request.app.state, passcode)

    response = team_response(request, page, "team_view.html" if wants_fragment(request) else "team.html")
    if live.may_ask(passcode):
        keep_cookie(response, PASSCODE_COOKIE, passcode, "/team")
    return response


@app.api_route("/teams", methods=READ_METHODS)
def owner(request: Request):
    return owner_response(request, request.cookies.get(OWNER_COOKIE, ""), OwnerPage())


@app.post("/teams")
async def owner_sign_in(request: Request):
    return owner_response(request, await read_passcode(request, OWNER_COOKIE), OwnerPage(error="This passcode is not correct."))


def owner_response(request: Request, passcode: str, page: OwnerPage) -> Response:
    """Show the visitors to the owner only. Without OWNER_PASSCODE on the server, the page does not exist."""
    state = request.app.state
    if not state.owner_passcode:
        raise HTTPException(status_code=404)
    if hmac.compare_digest(passcode.encode(), state.owner_passcode.encode()):
        page = OwnerPage(signed_in=True, teams=[
            (team, [choice for choice in state.live.choices if choice.entry_id == team.entry_id])
            for team in state.visits.teams()])
    response = templates.TemplateResponse(request, "teams.html", {"page": page})
    if page.signed_in:
        keep_cookie(response, OWNER_COOKIE, passcode, "/teams")
    return response


async def read_passcode(request: Request, cookie: str) -> str:
    form = parse_qs((await read_body(request, MAX_FORM_BYTES)).decode(errors="replace"))
    return form.get("passcode", [request.cookies.get(cookie, "")])[0].strip()


def keep_cookie(response: Response, name: str, value: str, path: str, samesite: str = "strict") -> None:
    response.set_cookie(name, value, max_age=COOKIE_S, path=path, secure=True, httponly=True, samesite=samesite)


def team_response(request: Request, page: TeamPage, template: str) -> Response:
    live = request.app.state.live
    page.knows_passcode = live.may_ask(request.cookies.get(PASSCODE_COOKIE, ""))
    page.news, page.news_check = live.news, live.news_check
    response = templates.TemplateResponse(request, template, {"page": page})
    if page.view:
        keep_cookie(response, TEAM_COOKIE, page.team_id, "/", samesite="lax")
    return response


def fill_team_page(page: TeamPage, action: str, state: State, passcode: str = "") -> None:
    started_at = time.perf_counter()
    result = "failed"
    try:
        if action == "ask":
            ask_the_models(page, state.live, passcode)
        page.view = state.live.view(int(page.team_id))
        state.visits.add(page.view.entry_id, page.view.team_name, "open" if page.ask_error else action)
        result = "answered"
    except LiveError as error:
        page.error = str(error)
        result = "refused"
    except FplUnavailable:
        page.error = "FPL does not answer at the moment. It is often down for updates around a deadline."
        result = "fpl_down"
    finally:
        TEAM_ANSWER_SECONDS.labels(action, result).observe(time.perf_counter() - started_at)


def ask_the_models(page: TeamPage, live: LiveTeams, passcode: str) -> None:
    """A refused question must not hide the saved plans, so its reason goes into the page."""
    try:
        page.failed_models = live.ask_models(int(page.team_id), passcode, page.goal)
    except LiveError as error:
        page.ask_error = str(error)


def ratio(results: list[bool]) -> Ratio | None:
    return Ratio(passed=sum(results), total=len(results)) if results else None


def run_row(run_id: str, exports: list[RunExport]) -> RunRow:
    """One row of the runs table, counting every case in the given runs."""
    run = exports[0].run
    cases = [case for export in exports for case in export.cases]

    answer_checks = []
    for case in cases:
        scores = [check.score for name, check in case.checks.items()
                  if name in ANSWER_CHECKS and check.score is not None]
        if scores:
            answer_checks.append(all(score == 1 for score in scores))

    latencies = [
        case.latency_s for case in cases if case.latency_s is not None]
    costs = []
    for export in exports:
        price = export.run.price
        for case in export.cases:
            if price and case.input_tokens is not None:
                costs.append((case.input_tokens * price.input +
                             case.output_tokens * price.output) / 1_000_000)

    return RunRow(
        run_id=run_id,
        dataset=f"{run.dataset_file.removesuffix('.jsonl')} · {run.dataset_hash[:6]}",
        case_count=len(cases),
        completed=ratio([case.status == "completed" for case in cases]),
        tool_selection=ratio(
            [case.checks["tool_selection"].score == 1 for case in cases]),
        argument_validity=ratio(
            [case.checks["argument_validity"].score == 1 for case in cases]),
        answer_checks=ratio(answer_checks),
        task_success=ratio([case.review.task_success ==
                           1 for case in cases if case.review]),
        model=run.model,
        temperature=run.temperature,
        median_latency_s=statistics.median(latencies) if latencies else None,
        cost_per_case_usd=statistics.mean(costs) if costs else None,
        commit=run.commit,
        created_at=run.created_at,
    )


def live_scores(choices: list[LiveChoice], goal: Goal) -> list[LiveScore]:
    """Real points against expected points. The difference uses the same teams and gameweeks for both models."""
    by_name = {}
    for choice in choices:
        if choice.goal == goal:
            by_name.setdefault(choice.saved.chosen_by, []).append(choice)

    scores = []
    for name, chosen in by_name.items():
        finished = [choice for choice in chosen if choice.finished]
        scores.append(LiveScore(
            name=name, choices=len(chosen), finished=len(finished),
            expected=statistics.mean(choice.saved.plan.expected_points for choice in finished or chosen),
            actual=statistics.mean(choice.saved.actual_points for choice in finished) if finished else None,
            against_projection=statistics.mean(
                choice.saved.actual_points - choice.projection_points for choice in finished) if finished else None))
    scores.sort(key=lambda score: (score.name != PROJECTION_MODEL, -(score.against_projection or 0), score.name))
    return scores


def compare_models() -> list[ModelScore]:
    """Every model on the same version of the agent: the newest version that several models were tested on."""
    full_runs = [export for export in EXPORTS if len(export.cases) == 20 and export.run.temperature == 0]
    by_commit = {}
    for export in full_runs:
        by_commit.setdefault(export.run.commit, {}).setdefault(export.run.model, []).append(export)
    compared = max((models for models in by_commit.values() if len(models) > 1),
                   key=lambda models: max(export.run.created_at for exports in models.values() for export in exports))
    scores = [ModelScore(MODEL_NAMES.get(model, model), run_row(model, exports)) for model, exports in compared.items()]
    scores.sort(key=lambda score: -(score.row.answer_checks.passed / score.row.answer_checks.total))
    return scores


@app.api_route("/evals", methods=READ_METHODS)
def evals(request: Request):
    exports_by_group = {}
    for export in sorted(EXPORTS, key=lambda export: export.run.created_at):
        exports_by_group.setdefault(export.run.group, []).append(export)

    groups = []
    for group, exports in exports_by_group.items():
        runs = [run_row(export.run.run_id, [export]) for export in exports]
        total = runs[0] if len(runs) == 1 else run_row(group, exports)
        groups.append(RunGroup(group=group, total=total, runs=runs))
    groups.sort(key=lambda group: group.total.created_at, reverse=True)

    failed_checks = []
    for case in LATEST.cases:
        failed = [name for name, check in case.checks.items()
                  if check.score == 0]
        if failed:
            failed_checks.append(FailedCheck(
                case_id=case.case_id,
                checks=[CHECK_LABELS[name] for name in failed],
                detail="; ".join(
                    item for name in failed for item in case.checks[name].detail),
            ))

    choices = request.app.state.live.choices
    page = EvalsPage(live={goal: live_scores(choices, goal) for goal in get_args(Goal)}, models=compare_models(),
                     latest=run_row(LATEST.run.run_id, [LATEST]), groups=groups, failed_checks=failed_checks)
    return templates.TemplateResponse(request, "evals.html", {"page": page})
