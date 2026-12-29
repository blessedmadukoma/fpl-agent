"""Replay a season GW by GW: project with only what was known, then compare with reality."""

from __future__ import annotations

import pandas as pd

from fpl.backtest import metrics
from fpl.context import load_context
from fpl.projections.baseline import Projector
from fpl.storage import query

POOL_R = "regular starters (3+ starts in previous 4 GWs)"
POOL_O = "owned by 1%+ at the deadline"
POOL_ALL = "all players"


def replay(con, season: str, projector: Projector, gws: range) -> pd.DataFrame:
    """One row per player per GW: projection `ep`, realised `pts` and pool flags."""
    outcomes = query(con, "select gw, element, total_points as pts, starts from player_gw where season = ?", [season])
    contexts = (load_context(con, season, gw) for gw in gws)
    projected = pd.concat((ctx.state[["element", "selected"]].assign(gw=ctx.gw).merge(
        projector(ctx).rename("ep").rename_axis("element").reset_index(), on="element") for ctx in contexts), ignore_index=True)
    frame = projected.merge(outcomes[["gw", "element", "pts"]], on=["gw", "element"]).merge(
        pool_flags(outcomes), on=["gw", "element"], how="left")
    return frame.assign(pool_R=frame.pool_R.fillna(False).astype(bool), pool_O=frame.selected >= 1.0)


def pool_flags(outcomes: pd.DataFrame) -> pd.DataFrame:
    """Pool R membership per (gw, element), using only earlier GWs."""
    df = outcomes.sort_values(["element", "gw"])
    starts = (df.starts > 0).astype(int).groupby(df.element).transform(lambda s: s.shift(1).rolling(4, min_periods=4).sum())
    return df[["gw", "element"]].assign(pool_R=starts >= 3)


def summarise(frame: pd.DataFrame, k: int = 15) -> tuple[pd.DataFrame, dict]:
    """The metrics table used throughout the guide, plus the top-k check."""
    pools = {POOL_R: frame[frame.pool_R], POOL_O: frame[frame.pool_O], POOL_ALL: frame}
    table = pd.DataFrame({
        "pool": name, "n": len(part), "rmse": metrics.rmse(part.ep, part.pts), "bias": metrics.bias(part.ep, part.pts),
        "rho": metrics.mean_rank_correlation(part, "ep", "pts")} for name, part in pools.items())
    projected, realised = metrics.top_k(frame, "ep", "pts", k=k)
    return table, {"top_k": k, "projected": projected, "realised": realised}
