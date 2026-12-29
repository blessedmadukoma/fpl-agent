"""The full points model: expected points per player per fixture, built from components.

E[pts] = appearance + goals + assists + clean sheet − goals conceded + saves
         + defensive contribution + bonus − cards              (01-reference.md H.1)

Minutes come from the minutes model, goal rates from the team model, and each player's
per-90 rates are shrunk towards his position's average (H.2). Non-linear terms (clean
sheets, goals conceded, saves, DefCon) are computed per minutes scenario: 60+ or 1-59.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.stats import nbinom

from fpl.checks import load_rules
from fpl.context import GwContext
from fpl.projections import minutes as minutes_model
from fpl.projections.goals import expected_floor
from fpl.projections.teams import fixture_rates, team_view
from fpl.scoring import DEFCON_THRESHOLD, Rules
from fpl.storage import query

PRIOR_90S = 6.0
PREVIOUS_SEASON_WEIGHT = 0.5
DEFCON_DISPERSION = 16.0
RATE_STATS = ["expected_goals", "expected_assists", "defensive_contribution", "saves", "yellow_cards"]


@dataclass
class PointsModel:
    con: object
    minutes: minutes_model.MinutesModel
    previous: pd.DataFrame
    rules: Rules

    def project(self, ctx: GwContext, gws: list[int]) -> pd.DataFrame:
        """One row per player per fixture in `gws`, with every component and `ep`."""
        players = ctx.state.set_index("element")[["code", "team", "position"]]
        rates = shrunk_rates(ctx.history, players, self.previous)
        rows = players.join(self.minutes.predict(minutes_model.features(ctx))).join(rates).reset_index().merge(
            team_view(fixture_rates(self.con, ctx, gws)), on="team")
        return add_components(rows, self.minutes, self.rules, fit_bonus(ctx.history))

    def __call__(self, ctx: GwContext) -> pd.Series:
        """Projector interface (one GW), so the backtest can score this model."""
        rows = self.project(ctx, [ctx.gw])
        return rows.groupby("element").ep.sum().reindex(ctx.state.element, fill_value=0.0).rename("ep")

    def horizon(self, ctx: GwContext, gws: list[int]) -> pd.DataFrame:
        return gw_totals(self.project(ctx, gws), ctx, gws)


def gw_totals(rows: pd.DataFrame, ctx: GwContext, gws: list[int]) -> pd.DataFrame:
    """Players × GWs of expected points, from one row per player per fixture."""
    table = rows.pivot_table(index="element", columns="gw", values="ep", aggfunc="sum")
    return table.reindex(index=ctx.state.element, columns=gws).fillna(0.0)


def build(con, season: str, first_gw: int, previous_season: str | None) -> PointsModel:
    """Train on data from before `first_gw` only, so the model can be backtested honestly."""
    return PointsModel(
        con, minutes_model.train(con, minutes_model.training_gws(con, season, first_gw, previous_season)),
        season_totals(con, previous_season) if previous_season else pd.DataFrame(), load_rules(con, season))


def season_totals(con, season: str) -> pd.DataFrame:
    """Minutes and rate stats per player code for a whole season."""
    sql = f"""
        select s.code, sum(p.minutes) as minutes, {", ".join(f"sum(p.{c}) as {c}" for c in RATE_STATS)}
        from player_gw p join (select distinct element, code from state where season = ?) s using (element)
        where p.season = ? group by s.code
    """
    return query(con, sql, [season, season]).set_index("code")


def shrunk_rates(history: pd.DataFrame, players: pd.DataFrame, previous: pd.DataFrame) -> pd.DataFrame:
    """Per-90 rates: (k·prior + events) / (k + 90s played). Prior = the position's average."""
    totals = history.groupby("element")[["minutes", *RATE_STATS]].sum().reindex(players.index, fill_value=0.0)
    if not previous.empty:
        totals = totals + PREVIOUS_SEASON_WEIGHT * previous.reindex(players.code.to_numpy()).fillna(0.0).set_axis(players.index)

    pooled = totals.join(players.position).groupby("position").sum()
    prior = pooled[RATE_STATS].div(pooled.minutes / 90, axis=0).reindex(players.position.to_numpy()).set_axis(players.index)
    return (PRIOR_90S * prior + totals[RATE_STATS]).div(PRIOR_90S + totals.minutes / 90, axis=0).add_suffix("_90")


def fit_bonus(history: pd.DataFrame) -> pd.DataFrame:
    """Bonus per appearance ≈ a + b·goals + c·assists + d·clean sheet + e·(60+), per position.

    Fitted on this season only, because the BPS rules changed for 2026/27.
    """
    coefficients = {}
    for position, rows in history[history.minutes > 0].groupby("position"):
        x = np.column_stack([np.ones(len(rows)), rows.goals_scored, rows.assists, rows.clean_sheets, rows.minutes >= 60])
        coefficients[position] = np.linalg.lstsq(x, rows.bonus.to_numpy(), rcond=None)[0]
    return pd.DataFrame(coefficients, index=["base", "goal", "assist", "clean_sheet", "long_play"]).T


def add_components(df: pd.DataFrame, minutes: minutes_model.MinutesModel, rules: Rules, bonus: pd.DataFrame) -> pd.DataFrame:
    pos, per_90 = df.position, df.e_minutes / 90
    scenarios = [(df.p_60, minutes.minutes_if_60 / 90), (df.p_short, minutes.minutes_if_short / 90)]

    def points(stat):
        return pos.map(lambda position: rules.points(stat, position))

    df["pts_appearance"] = 2 * df.p_60 + 1 * df.p_short
    df["e_goals"] = per_90 * df.expected_goals_90 * df.attack_factor
    df["e_assists"] = per_90 * df.expected_assists_90 * df.attack_factor
    df["pts_goals"] = df.e_goals * points("goals_scored")
    df["pts_assists"] = df.e_assists * points("assists")
    df["p_clean_sheet_60"] = df.p_60 * df.p_clean_sheet
    df["pts_clean_sheet"] = df.p_clean_sheet_60 * points("clean_sheets")
    df["pts_conceded"] = sum(p * expected_floor(df.lambda_against * share, 2) for p, share in scenarios) * points("goals_conceded")
    df["pts_saves"] = sum(p * expected_floor(df.saves_90 * share, 3) for p, share in scenarios) * points("saves") * (pos == "GKP")
    threshold = pos.map(DEFCON_THRESHOLD).to_numpy()
    df["p_defcon"] = sum(p * _p_at_least(df.defensive_contribution_90 * share, threshold) for p, share in scenarios)
    df["pts_defcon"] = df.p_defcon * points("defensive_contribution")
    b = bonus.reindex(pos.to_numpy()).fillna(0.0).set_axis(df.index)
    df["pts_bonus"] = (b.base * (df.p_60 + df.p_short) + b.goal * df.e_goals + b.assist * df.e_assists
                       + b.clean_sheet * df.p_clean_sheet_60 + b.long_play * df.p_60).clip(lower=0)
    df["pts_cards"] = per_90 * df.yellow_cards_90 * points("yellow_cards")
    df["ep"] = df.filter(regex="^pts_").sum(axis=1)
    return df


def _p_at_least(mean: pd.Series, threshold: np.ndarray, dispersion: float = DEFCON_DISPERSION) -> np.ndarray:
    """P(X ≥ threshold) for a negative binomial with the given mean and dispersion."""
    mean = np.maximum(mean.to_numpy(dtype=float), 1e-9)
    p = dispersion / (dispersion + mean)
    return 1 - nbinom.cdf(np.minimum(threshold, 10**6) - 1, dispersion, p)
