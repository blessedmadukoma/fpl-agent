"""Expected goals for every fixture in the horizon, for clean sheets and opponent strength.

Two sources (01-reference.md H.4):
- the next GW: bookmaker odds, when football-data has them;
- later GWs, or when odds are missing: team ratings fitted to the odds-implied λ of past
  fixtures. Fitting to odds rather than to goals gives far less noisy ratings.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from fpl.context import GwContext
from fpl.storage import query

DECAY_PER_DAY = 0.005
RIDGE = 2.0


@dataclass(frozen=True)
class TeamRatings:
    base: float
    home: float
    attack: dict[int, float]
    defence: dict[int, float]

    def rates(self, team_h: int, team_a: int) -> tuple[float, float]:
        attack, defence = self.attack, self.defence
        return (float(np.exp(self.base + self.home + attack.get(team_h, 0.0) - defence.get(team_a, 0.0))),
                float(np.exp(self.base + attack.get(team_a, 0.0) - defence.get(team_h, 0.0))))

    def average_rate(self, team: int) -> float:
        """λ against an average opponent, with half the home advantage."""
        return float(np.exp(self.base + self.home / 2 + self.attack.get(team, 0.0)))


def fit_ratings(matches: pd.DataFrame, teams: list[int], ridge: float = RIDGE) -> TeamRatings:
    """Weighted ridge regression of log λ on attack, defence and home advantage.

    `matches` has team_h, team_a, lambda_h, lambda_a and weight.
    """
    n, index = len(teams), {team: i for i, team in enumerate(teams)}
    sides = [(m.team_h, m.team_a, 1.0, m.lambda_h, m.weight) for m in matches.itertuples()]
    sides += [(m.team_a, m.team_h, 0.0, m.lambda_a, m.weight) for m in matches.itertuples()]
    x = np.zeros((len(sides), 2 + 2 * n))
    for row, (attacker, defender, is_home, *_) in zip(x, sides):
        row[[0, 1, 2 + index[attacker], 2 + n + index[defender]]] = 1.0, is_home, 1.0, -1.0
    y, w = np.log([side[3] for side in sides]), np.sqrt([side[4] for side in sides])
    design = np.vstack([x * w[:, None], np.hstack([np.zeros((2 * n, 2)), np.sqrt(ridge) * np.eye(2 * n)])])
    coef, *_ = np.linalg.lstsq(design, np.concatenate([y * w, np.zeros(2 * n)]), rcond=None)
    return TeamRatings(coef[0], coef[1], dict(zip(teams, coef[2:])), dict(zip(teams, coef[2 + n:])))


def fixture_rates(con, ctx: GwContext, gws: list[int]) -> pd.DataFrame:
    """λ for every fixture of `gws`: odds for ctx.gw where available, ratings otherwise."""
    odds = query(con, "select * from odds where season = ? and gw <= ?", [ctx.season, ctx.gw])
    ratings = ratings_at(ctx, odds)
    market = odds[odds.gw == ctx.gw].set_index("fixture_id")
    upcoming = ctx.fixtures.loc[ctx.fixtures.gw.isin(gws), ["fixture_id", "gw", "team_h", "team_a"]]
    rated = pd.DataFrame([ratings.rates(*pair) for pair in zip(upcoming.team_h, upcoming.team_a)],
                         index=upcoming.index, columns=["lambda_h", "lambda_a"], dtype=float)
    for column in rated:
        upcoming[column] = upcoming.fixture_id.map(market[column]).fillna(rated[column])
    return upcoming.assign(
        source=np.where(upcoming.fixture_id.isin(market.index), "odds", "ratings"),
        avg_h=upcoming.team_h.map(ratings.average_rate), avg_a=upcoming.team_a.map(ratings.average_rate)).reset_index(drop=True)


def ratings_at(ctx: GwContext, odds: pd.DataFrame) -> TeamRatings:
    """Ratings from the odds of fixtures played before ctx.gw (no leakage)."""
    past = odds[odds.gw < ctx.gw].merge(ctx.fixtures[["fixture_id", "kickoff"]], on="fixture_id")
    days_ago = (ctx.deadline - past.kickoff).dt.total_seconds() / 86400
    return fit_ratings(past.assign(weight=np.exp(-DECAY_PER_DAY * days_ago.to_numpy())), sorted(ctx.teams.team_id))


def team_view(rates: pd.DataFrame) -> pd.DataFrame:
    """One row per team per fixture: own λ (for attack) and opponent λ (for clean sheets)."""
    sides = [rates.rename(columns={f"team_{own}": "team", f"team_{other}": "opponent", f"lambda_{own}": "lambda_for",
                                   f"lambda_{other}": "lambda_against", f"avg_{own}": "lambda_avg"}).assign(home=own == "h")
             for own, other in ("ha", "ah")]
    view = pd.concat(sides, ignore_index=True)[
        ["fixture_id", "gw", "team", "opponent", "lambda_for", "lambda_against", "lambda_avg", "source", "home"]]
    return view.assign(p_clean_sheet=np.exp(-view.lambda_against), attack_factor=view.lambda_for / view.lambda_avg)
