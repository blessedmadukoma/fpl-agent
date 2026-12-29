"""Score the minutes model against simple lookup tables, on GWs it was not trained on."""

from __future__ import annotations

import pandas as pd

from fpl.backtest.metrics import log_loss
from fpl.projections import minutes as mm


def minutes_backtest(con, season: str, split_gw: int = 20, last_gw: int = 38) -> pd.DataFrame:
    train_gws = [(season, gw) for gw in range(2, split_gw)]
    train = mm.training_rows(con, train_gws)
    test = mm.training_rows(con, [(season, gw) for gw in range(split_gw, last_gw + 1)])
    predicted = mm.train(con, train_gws).predict(test)

    def lookup(*keys: str) -> pd.Series:
        """The mean of the training rows with the same keys, or of the ones with the same first key."""
        rates = test[list(keys)].merge(train.groupby(list(keys)).played_60.mean().reset_index(), how="left", on=list(keys))
        return pd.Series(rates.played_60.to_numpy(), test.index).fillna(test[keys[0]].map(train.groupby(keys[0]).played_60.mean()))

    candidates = [
        ("constant rate", "60+ minutes", pd.Series(train.played_60.mean(), index=test.index), test.played_60),
        ("started last GW", "60+ minutes", lookup("started_last"), test.played_60),
        ("started last GW x flag", "60+ minutes", lookup("started_last", "flag"), test.played_60),
        ("minutes model", "60+ minutes", predicted.p_60, test.played_60),
        ("minutes model", "started", predicted.p_start, test.started)]
    return pd.DataFrame({"model": name, "target": target, "log_loss": log_loss(p, y), "test_rows": len(test)}
                        for name, target, p, y in candidates)
