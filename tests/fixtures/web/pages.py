"""Example page data with real figures, for building and testing the templates without the app."""

from datetime import UTC, datetime, timedelta

from fpl.agent.schemas import MyTeamSchema, SquadPlayerSchema
from fpl.live import OwnResult, PlayerFlag, TeamView
from fpl.optimise.chip_decision import ChipOption
from fpl.options import GameweekOptions, GameweekPlan, Match, Move, MovePlayer, PlanPlayer
from fpl.plans import LiveChoice, SavedGameweek, SavedPlan
from fpl.team_state import TeamState
from fpl.web.app import CASES, TeamPage

LATEST_RUN = "step19e-glm-5-3-cloud-t0-r1"


def answer_page(run_id: str = LATEST_RUN, case_id: str = "ambiguous-player-name") -> dict:
    run, case = CASES[run_id, case_id]
    return {"run": run, "case": case.model_copy()}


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


def gameweek_plan(title="No transfer", chip=None, captain=13, buys=(), points=4.0) -> GameweekPlan:
    players = [PlanPlayer(element_id=number, name=f"Player {number}", position=position, club="ARS",
                          expected_points=points, fixture="LEE (A)")
               for number, position in enumerate(POSITIONS, start=1)]
    starters = {1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 15}
    return GameweekPlan(title=title, chip=chip, sells=["Player 12"] if buys else [], buys=list(buys),
                        xi=[player for player in players if player.element_id in starters],
                        bench=[player for player in players if player.element_id not in starters],
                        captain=captain, vice_captain=14, hits=0, horizon_gain=0.0)


def move() -> Move:
    def player(name, opponent, points):
        return MovePlayer(name=name, club="ARS", price=65, news=None, matches=[
            Match(gw=gw, opponent=opponent, expected_points=points) for gw in (18, 19)])
    return Move(sell=player("Player 12", "LIV (A)", 2.0), buy=player("Player 16", "SUN (H)", 5.0),
                reason="Player 16 is expected to score 6.0 more points.")


def gameweek_options(gw=18) -> GameweekOptions:
    return GameweekOptions(
        season="2026-27", gw=gw, model_choice=0, free_transfers=2,
        plans=[gameweek_plan().model_copy(update={"reason": "Save the valued chips this GW."}),
               gameweek_plan("1 transfer", buys=["Player 16"], points=4.5),
               gameweek_plan("Triple Captain", chip="3xc")],
        chips=[ChipOption("3xc", "Triple Captain", True, expires_gw=19, gain_now=5.5, best_gw=18, best_gain=5.5)])


def saved_week(gw=18, finished=False, plans=None) -> SavedGameweek:
    options = gameweek_options(gw)
    plans = plans or [SavedPlan("Projection model", options.plans[0]), SavedPlan("", options.plans[1]),
                      SavedPlan("", options.plans[2])]
    return SavedGameweek(gw, finished, plans)


def team_view(weeks=None, own_results=None, models=("GLM 5.4",), deadline=None) -> TeamView:
    weeks = [saved_week()] if weeks is None else weeks
    return TeamView(
        entry_id=1, team_name="Example FC", based_on_gw=17, gw=18, deadline=deadline or datetime.now(UTC) + timedelta(hours=1),
        as_of=SNAPSHOT_AT, bank_in_tenths=15, free_transfers=2, chips=gameweek_options().chips,
        squad=squad_answer().squad_players, players={number: f"Player {number}" for number in range(1, 17)},
        flags=[PlayerFlag("Player 3", "ARS", 75, "Knee injury - 75% chance of playing", SNAPSHOT_AT)], gameweeks={"season": weeks, "week": weeks}, own_results=own_results or {},
        models_to_ask={"season": list(models), "week": list(models)})


def finished_view() -> TeamView:
    played = saved_week(17, True, [
        SavedPlan("Projection model", gameweek_plan(), 58),
        SavedPlan("Kimi K3.1 Pro", gameweek_plan("Triple Captain", chip="3xc"), 61),
        SavedPlan("", gameweek_plan("1 transfer", buys=["Player 16"]), 49)])
    return team_view([saved_week(), played], {17: OwnResult(60, "Player 13", "3xc", 0, [1, 3, 4, 5, 8, 9, 10, 11, 13, 14, 2])})


def team_page(view=None, **fields) -> TeamPage:
    return TeamPage(team_id="1", view=view or team_view(), **fields)


def live_choices() -> list[LiveChoice]:
    plan = gameweek_plan("1 transfer", buys=["Player 16"]).model_copy(update={"reason": "Player 16 has the better match."})
    return [LiveChoice(1, 18, False, "season", SavedPlan("GLM 5.4", plan, None, SNAPSHOT_AT), None),
            LiveChoice(1, 17, True, "week", SavedPlan("Projection model", gameweek_plan(), 58, SNAPSHOT_AT), 58),
            LiveChoice(1, 17, True, "week", SavedPlan("GLM 5.4", plan, 51, SNAPSHOT_AT), 58)]
