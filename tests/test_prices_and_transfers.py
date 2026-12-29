import pandas as pd
import pytest

from fpl.optimise.prices import selling_price
from fpl.team_state import NoSquadYet, free_transfers, reconstruct


def test_selling_price_keeps_half_the_rise_rounded_down():
    assert selling_price(purchase_price=60, now_cost=63) == 61
    assert selling_price(purchase_price=60, now_cost=64) == 62


def test_selling_price_takes_the_whole_fall():
    assert selling_price(purchase_price=60, now_cost=58) == 58
    assert selling_price(purchase_price=60, now_cost=60) == 60


def _weeks(*transfers):
    return [{"event": gw, "event_transfers": n} for gw, n in enumerate(transfers, start=1)]


def test_free_transfers_roll_over_and_cap_at_five():
    assert free_transfers(_weeks(0, 0, 0), {},
                          started_event=1, max_free=5) == 3
    assert free_transfers(_weeks(0, 0, 0, 0, 0, 0, 0, 0),
                          {}, started_event=1, max_free=5) == 5


def test_a_hit_leaves_one_free_transfer():
    assert free_transfers(_weeks(0, 3), {}, started_event=1, max_free=5) == 1


def test_wildcard_week_keeps_saved_transfers_without_the_plus_one():
    assert free_transfers(
        _weeks(0, 0, 9), {3: "wildcard"}, started_event=1, max_free=5) == 2


def test_the_example_team():
    assert free_transfers(_weeks(0, 0, 0, 2, 2), {},
                          started_event=1, max_free=5) == 1


class _Client:
    def __init__(self, chips):
        self.chips = chips

    def entry(self, entry_id):
        return {"name": "Test FC", "started_event": 1}

    def entry_history(self, entry_id):
        return {"current": [{"event": 1, "event_transfers": 0, "bank": 10},
                            {"event": 2, "event_transfers": 0, "bank": 10}],
                "chips": self.chips}

    def entry_transfers(self, entry_id):
        return [{"event": 3, "time": "2026-12-05T09:43:00Z", "element_out": 1, "element_in": 16,
                 "element_out_cost": 50, "element_in_cost": 50}]

    def entry_picks(self, entry_id, gw):
        return {"picks": [{"element": e} for e in range(1, 16)]}


def _rebuild(chips):
    players = pd.DataFrame({"element": range(1, 17), "now_cost": 50, "cost_change_start": 0})
    boot = {"game_config": {"rules": {"max_extra_free_transfers": 4}},
            "chips": [{"name": "wildcard", "start_event": 2, "stop_event": 19}]}
    return reconstruct(_Client(chips), 1, players, next_gw=3, boot=boot)


def test_transfers_made_before_the_deadline_use_free_transfers():
    assert _rebuild(chips=[]).free_transfers == 1


def test_an_active_wildcard_keeps_the_saved_free_transfers():
    assert _rebuild(chips=[{"event": 3, "name": "wildcard"}]).free_transfers == 2


def test_a_team_without_a_played_gameweek_has_no_squad():
    client = _Client(chips=[])
    client.entry_history = lambda entry_id: {"current": [], "chips": []}

    with pytest.raises(NoSquadYet):
        reconstruct(client, 1, pd.DataFrame(), next_gw=3, boot={})
