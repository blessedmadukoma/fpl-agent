"""Minutes model: P(start), P(60+ minutes), P(any minutes) for each player in the next GW.

Logistic regressions on a few features that only use data from before the deadline:
recent starts and minutes, the season start rate, the FPL availability flag, the `news`
text ("Expected back 10 Oct") and position. See 01-reference.md H.3.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder

from fpl.context import GwContext, load_context
from fpl.storage import query

logger = logging.getLogger(__name__)

NUMERIC = ["started_last", "starts_last4", "minutes_last4", "season_start_rate", "games"]
CATEGORICAL = ["flag", "position", "news_kind"]
TARGETS = {"p_start": "started", "p_60": "played_60", "p_play": "played"}

EXPECTED_BACK = re.compile(r"Expected back (\d{1,2}) ([A-Z][a-z]{2})")


def flag_category(status: str, chance) -> str:
    """FPL status + chance of playing as one label (a flag is not a probability)."""
    if status in {"i", "s", "n", "u"} or chance == 0:
        return "out"
    if pd.isna(chance):
        return "none"
    return f"{status}{int(chance)}"


def news_kind(news: str, deadline: pd.Timestamp) -> str:
    """Classify the `news` text with a regular expression. No LLM needed for this part."""
    if not news:
        return "none"
    if match := EXPECTED_BACK.search(news):
        back = pd.Timestamp(f"{match[1]} {match[2]} {deadline.year}", tz="UTC")
        if back < deadline - pd.Timedelta(days=180):
            back += pd.DateOffset(years=1)
        return "back_by_deadline" if back <= deadline + pd.Timedelta(days=2) else "back_later"
    if "Unknown return date" in news:
        return "unknown_return"
    if "Suspended" in news:
        return "suspended"
    return "other"


def features(ctx: GwContext) -> pd.DataFrame:
    """One row per player in ctx.state, built only from data before ctx.gw."""
    history = ctx.history.sort_values("gw")
    history = history.assign(started=(history.starts > 0).astype(float))
    per_player, recent = history.groupby("element"), history.groupby("element").tail(4).groupby("element")
    state = ctx.state.set_index("element")
    return pd.DataFrame({
        "started_last": per_player.started.last(), "starts_last4": recent.started.mean(),
        "minutes_last4": recent.minutes.mean() / 90, "season_start_rate": per_player.started.mean(),
        "games": per_player.size()}).reindex(state.index).fillna(0.0).assign(
            flag=[flag_category(*pair) for pair in zip(state.status, state.chance)], position=state.position,
            news_kind=[news_kind(news, ctx.deadline) for news in state.news.fillna("")])


def outcomes(con, season: str, gw: int) -> pd.DataFrame:
    rows = query(con, "select element, starts, minutes from player_gw where season = ? and gw = ?", [season, gw]).set_index("element")
    return pd.DataFrame({"started": rows.starts > 0, "played_60": rows.minutes >= 60, "played": rows.minutes > 0}).astype(int)


def training_rows(con, season_gws: list[tuple[str, int]]) -> pd.DataFrame:
    return pd.concat(features(load_context(con, season, gw)).join(outcomes(con, season, gw), how="inner")
                     .assign(season=season, gw=gw) for season, gw in season_gws)


@dataclass
class MinutesModel:
    models: dict
    minutes_if_60: float
    minutes_if_short: float

    @classmethod
    def fit(cls, rows: pd.DataFrame, minutes: pd.Series) -> "MinutesModel":
        models = {}
        for name, target in TARGETS.items():
            encoder = ColumnTransformer(
                [("categories", OneHotEncoder(handle_unknown="ignore"), CATEGORICAL)], remainder="passthrough")
            models[name] = make_pipeline(encoder, LogisticRegression(C=1.0, max_iter=2000)).fit(
                rows[CATEGORICAL + NUMERIC], rows[target])
        return cls(models, float(minutes[minutes >= 60].clip(upper=90).mean()), float(minutes[minutes.between(1, 59)].mean()))

    def predict(self, table: pd.DataFrame) -> pd.DataFrame:
        x = table[CATEGORICAL + NUMERIC]
        out = pd.DataFrame({name: model.predict_proba(x)[:, 1] for name, model in self.models.items()}, index=table.index)
        out["p_play"] = np.maximum(out.p_play, out.p_60)
        out["p_start"] = np.minimum(out.p_start, out.p_play)
        out["p_short"] = out.p_play - out.p_60
        out["e_minutes"] = out.p_60 * self.minutes_if_60 + out.p_short * self.minutes_if_short
        return out


def train(con, season_gws: list[tuple[str, int]]) -> MinutesModel:
    minutes = pd.concat(query(con, "select minutes from player_gw where season = ? and gw = ?", [season, gw]).minutes
                        for season, gw in season_gws)
    return MinutesModel.fit(training_rows(con, season_gws), minutes)


def training_gws(con, season: str, before_gw: int, previous_season: str | None) -> list[tuple[str, int]]:
    """Available training GWs, excluding this season's target GW and later.

    Require a deadline and saved state with matching player results. A live
    update can recover past results, but not a missing historical state.
    """
    gws = [(season, gw) for gw in range(2, before_gw)]
    if previous_season:
        stored = query(con, "select distinct gw from state where season = ? and gw >= 2 order by gw", [previous_season])
        gws = [(previous_season, int(gw)) for gw in stored.gw] + gws

    available = set(query(con, """
        select distinct s.season, s.gw
        from state s
        join events e on e.season = s.season and e.gw = s.gw
        join player_gw p on p.season = s.season and p.gw = s.gw and p.element = s.element
        where s.season in (?, ?) and s.gw >= 2 and e.deadline is not null
    """, [season, previous_season]).itertuples(index=False, name=None))
    if skipped := [pair for pair in gws if pair not in available]:
        logger.warning("Skipping minutes-model training weeks with missing saved state, deadline or matching player results: %s",
                       ", ".join(f"{season} GW{gw}" for season, gw in skipped))
    selected = [pair for pair in gws if pair in available]
    if not selected:
        raise LookupError("No usable minutes-model training gameweeks. Load historical saved state, deadlines and matching "
                          "player results; a current update cannot recreate missing historical state.")
    return selected
