import math

import duckdb

from fpl.agent.schemas import (
    ChipGwValues, ChipValuesInput, ChipValuesResult, ComparedPlayer, ComparePlayersInput, ComparePlayersResult,
    FixtureOutlookInput, FixtureOutlookResult, FixtureProjection, HistoricalLeader, HistoricalLeadersInput,
    HistoricalLeadersResult, MyTeamInput, MyTeamSchema, PlayerDetails, PlayerGwResult, PlayerProjection, PlayerSummaryInput,
    PlayerSummaryResult, RecommendationInput, RecommendationResult, SelectedGwPlan, SquadPlayerSchema,
)
from fpl.context import load_context
from fpl.optimise.chip_decision import chip_projection_gws
from fpl.optimise.chips import best_gws, chip_values
from fpl.optimise.solver import SolverSettings
from fpl.projections import registry
from fpl.projections.horizon import horizon_table
from fpl.projections.teams import fixture_rates, team_view
from fpl.recommend import recommend_from_projections

Connection = duckdb.DuckDBPyConnection


def get_my_team(snapshot_context, con: Connection, request: MyTeamInput | None = None) -> MyTeamSchema:
    """Return the frozen Fantasy Premier League squad, remaining transfer budget (“bank”), free transfers and chips. Bank and player prices are stored in tenths of a million pounds."""
    manifest, team = snapshot_context["manifest"], snapshot_context["team"]
    squad = []
    for owned in team.squad:
        player = _player_details(con, manifest, owned.element)
        squad.append(SquadPlayerSchema(
            **player.model_dump(), purchase_price=owned.purchase_price, selling_price=owned.selling_price,
            price_change_since_purchase=player.current_price - owned.purchase_price,
            selling_price_below_current=player.current_price - owned.selling_price))
    return MyTeamSchema(
        snapshot_id=manifest["snapshot_id"], snapshot_created_at=manifest["created_at"], season=manifest["season"],
        target_gw=manifest["gw"], deadline=manifest["deadline"], team_name=team.team_name, based_on_gw=team.based_on_gw,
        bank_in_tenths=team.bank, free_transfers=team.free_transfers, available_chips=list(team.chips_available),
        used_chips=list(team.chips_used), squad_players=squad)


def _metadata(snapshot_context) -> dict:
    manifest = snapshot_context["manifest"]
    return {"snapshot_id": manifest["snapshot_id"], "as_of": manifest["created_at"], "season": manifest["season"],
            "target_gw": manifest["gw"]}


def _club_name(con: Connection, season: str, team_id: int) -> str:
    row = con.execute("select name from teams where season = ? and team_id = ?", [season, team_id]).fetchone()
    if row is None:
        raise LookupError(f"Club {team_id} is missing in {season}")
    return row[0]


def _player_details(con: Connection, manifest: dict, element_id: int) -> PlayerDetails:
    season, gw = manifest["season"], manifest["gw"]
    row = con.execute("select web_name, position, team, now_cost, status, news from state "
                      "where season = ? and gw = ? and element = ?", [season, gw, element_id]).fetchone()
    if row is None:
        raise LookupError(f"Player {element_id} is missing in {season} GW{gw}")
    return PlayerDetails(element_id=element_id, player_name=row[0], position=row[1], club=_club_name(con, season, row[2]),
                         current_price=row[3], status=row[4], news=row[5])


def _context(snapshot_context, con: Connection, horizon: int = 1):
    """The frozen context, and the requested GWs that remain in this season."""
    ctx = load_context(con, snapshot_context["manifest"]["season"], snapshot_context["manifest"]["gw"])
    return ctx, list(range(ctx.gw, min(ctx.gw + horizon, 39)))


def _project_horizon(con: Connection, ctx, model: str, gws: list[int]):
    projected = horizon_table(ctx, registry.build(model, con, ctx.season, first_gw=ctx.gw), gws)
    if not all(math.isfinite(float(value)) for value in projected.to_numpy().flat):
        raise ValueError("Projection model returned non-finite expected points")
    return projected


def get_player_summary(snapshot_context, con: Connection, request: PlayerSummaryInput) -> PlayerSummaryResult:
    """Return recent observed GW results and a next-GW projection for one player."""
    request = PlayerSummaryInput.model_validate(request)
    player = _player_details(con, snapshot_context["manifest"], request.element_id)
    ctx, gws = _context(snapshot_context, con)
    history = con.execute(
        "select gw, minutes, total_points, goals_scored, assists, clean_sheets from player_gw "
        "where season = ? and element = ? and gw < ? and gw >= ? order by gw",
        [ctx.season, request.element_id, ctx.gw, max(1, ctx.gw - request.history_gws)]).fetchall()
    expected = _project_horizon(con, ctx, request.model, gws).at[request.element_id, ctx.gw]
    return PlayerSummaryResult(
        **_metadata(snapshot_context), player=player, model=request.model,
        history=[PlayerGwResult(**dict(zip(PlayerGwResult.model_fields, row))) for row in history],
        projection=PlayerProjection(gw=ctx.gw, expected_points=float(expected)))


def compare_players(snapshot_context, con: Connection, request: ComparePlayersInput) -> ComparePlayersResult:
    """Compare two to five players using the same model and frozen GW horizon."""
    request = ComparePlayersInput.model_validate(request)
    details = [_player_details(con, snapshot_context["manifest"], element) for element in request.element_ids]
    ctx, gws = _context(snapshot_context, con, request.horizon)
    projected = _project_horizon(con, ctx, request.model, gws)
    totals = {element: float(projected.loc[element, gws].sum()) for element in request.element_ids}
    best = max(totals.values())
    return ComparePlayersResult(
        **_metadata(snapshot_context), gws=gws, model=request.model,
        best_element_ids=[element for element, total in totals.items() if total == best],
        players=[ComparedPlayer(
            player=player, total_expected_points=totals[player.element_id],
            expected_points_behind_best=best - totals[player.element_id],
            projections=[PlayerProjection(gw=gw, expected_points=float(projected.at[player.element_id, gw])) for gw in gws],
        ) for player in details])


def get_fixture_outlook(snapshot_context, con: Connection, request: FixtureOutlookInput) -> FixtureOutlookResult:
    """Return each scheduled fixture's attack and clean-sheet estimates for a club."""
    request = FixtureOutlookInput.model_validate(request)
    club = _club_name(con, snapshot_context["manifest"]["season"], request.team_id)
    ctx, gws = _context(snapshot_context, con, request.horizon)
    rates = team_view(fixture_rates(con, ctx, gws))
    fixtures = [
        FixtureProjection(
            fixture_id=int(row.fixture_id), gw=int(row.gw), opponent_id=int(row.opponent),
            opponent=_club_name(con, ctx.season, int(row.opponent)), home=bool(row.home),
            expected_goals_for=float(row.lambda_for), expected_goals_against=float(row.lambda_against),
            clean_sheet_probability=float(row.p_clean_sheet), source=row.source)
        for row in rates[rates.team == request.team_id].sort_values(["gw", "fixture_id"]).itertuples()]
    return FixtureOutlookResult(**_metadata(snapshot_context), team_id=request.team_id, club=club, gws=gws, fixtures=fixtures)


def get_chip_values(snapshot_context, con: Connection, request: ChipValuesInput) -> ChipValuesResult:
    """Estimate chip gains for the frozen squad over a bounded horizon."""
    request = ChipValuesInput.model_validate(request)
    team = snapshot_context["team"]
    ctx, gws = _context(snapshot_context, con, request.horizon)
    values = chip_values(_project_horizon(con, ctx, request.model, gws), ctx.state, team)
    return ChipValuesResult(
        **_metadata(snapshot_context), model=request.model, available_chips=list(team.chips_available),
        values=[ChipGwValues(**row) for row in values.to_dict(orient="records")],
        best_gws=best_gws(values, ["triple_captain", "bench_boost", "free_hit"]),
        assumptions=[
            "Uses the current frozen squad in every GW; future transfers are not planned.",
            "Values are hypothetical gains even for chips that are no longer available.",
            "The existing optimiser includes its default bench weight in squad selection.",
            "best_gws discounts each later GW by 0.9, as the transfer solver does; ties select the earliest GW.",
        ])


def get_historical_leaders(snapshot_context, con: Connection, request: HistoricalLeadersInput) -> HistoricalLeadersResult:
    """Rank observed player-GW statistics for a finished GW in the frozen season."""
    request = HistoricalLeadersInput.model_validate(request)
    season, target_gw = snapshot_context["manifest"]["season"], snapshot_context["manifest"]["gw"]
    event = con.execute("select finished from events where season = ? and gw = ?", [season, request.gw]).fetchone()
    if request.gw >= target_gw or event is None or not event[0]:
        raise ValueError("Choose a finished GW before the snapshot's target GW")

    rows = con.execute(
        f"select element, position, team, {request.statistic} from player_gw "
        "where season = ? and gw = ? and position = coalesce(?, position) "
        f"order by {request.statistic} desc, element asc limit ?",
        [season, request.gw, request.position, request.limit]).fetchall()
    if not rows:
        raise LookupError(f"No matching player results for {season} GW{request.gw}")

    leaders = []
    for rank, (element, position, club_id, value) in enumerate(rows, start=1):
        name = con.execute("select web_name from state where season = ? and element = ? and gw <= ? order by gw desc limit 1",
                           [season, element, target_gw]).fetchone()
        if name is None:
            raise LookupError(f"No frozen player name for element {element}")
        leaders.append(HistoricalLeader(rank=rank, element_id=element, player_name=name[0], position=position,
                                        club=_club_name(con, season, club_id), value=float(value)))
    return HistoricalLeadersResult(**_metadata(snapshot_context), gw=request.gw, statistic=request.statistic,
                                   position=request.position, leaders=leaders)


def get_recommendation(snapshot_context, con: Connection, request: RecommendationInput) -> RecommendationResult:
    """Recommend transfers, a starting XI, captain, bench and chip timing from a frozen snapshot."""
    request = RecommendationInput.model_validate(request)
    team = snapshot_context["team"]
    ctx, gws = _context(snapshot_context, con, request.horizon)
    chip_gws = chip_projection_gws(team, ctx.gw)
    projected = _project_horizon(con, ctx, request.model, sorted(set(gws + chip_gws)))
    result = recommend_from_projections(
        ctx, team, projected[gws], SolverSettings(max_hits_per_gw=request.max_hits), request.threshold,
        chip_ep=projected[chip_gws] if chip_gws else None)

    plans = [SelectedGwPlan(gw=plan.gw, buys=plan.buy, sells=plan.sell, team_xi=plan.xi, ordered_bench=plan.bench,
                            captain=plan.captain, vice_captain=plan.vice, hits=plan.hits, expected_points=plan.expected_points)
             for plan in result.chosen.gws]
    elements = {element for plan in plans for element in plan.buys + plan.sells + plan.team_xi + plan.ordered_bench}
    return RecommendationResult(
        **_metadata(snapshot_context), model=request.model, actual_gws=gws, threshold=request.threshold,
        allowed_hits=request.max_hits, plan_objective=result.plan.objective, hold_objective=result.hold.objective,
        gain=result.gain, make_transfers=result.make_transfers, selected_gw_plans=plans,
        players=[_player_details(con, snapshot_context["manifest"], element) for element in sorted(elements)],
        chip_decision=result.chip_decision,
        assumptions=[
            "Uses frozen prices, squad and projections; no transfer is executed.",
            "The hold plan forbids transfers in the first GW only.",
            "Objectives include GW discounting, bench weighting and hit penalties.",
            "Later GW transfers are provisional plans, not actions to take now.",
        ])
