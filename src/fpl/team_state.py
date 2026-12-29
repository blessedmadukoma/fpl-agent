"""Rebuild my current squad, bank, free transfers and chips from public endpoints.

No login is needed. The picks for a GW become public once its deadline has passed.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from fpl.config import Settings
from fpl.context import GwContext, load_context, next_gw
from fpl.fplapi import FplClient
from fpl.optimise.prices import selling_price

TRANSFER_CHIPS = {"wildcard", "freehit"}


class NoSquadYet(LookupError):
    """The team has not played a gameweek, so its squad is not public."""


@dataclass(frozen=True)
class SquadPlayer:
    element: int
    purchase_price: int
    selling_price: int


@dataclass(frozen=True)
class TeamState:
    entry_id: int
    team_name: str
    based_on_gw: int
    squad: tuple[SquadPlayer, ...]
    bank: int
    free_transfers: int
    chips_available: tuple[str, ...]
    chips_used: tuple[str, ...]

    @property
    def elements(self) -> list[int]:
        return [p.element for p in self.squad]

    def selling_prices(self) -> dict[int, int]:
        return {p.element: p.selling_price for p in self.squad}


def current_team(con, client: FplClient, entry_id: int) -> tuple[GwContext, TeamState]:
    """The context for the next GW and the squad I carry into it."""
    ctx = load_context(con, Settings.current_season, next_gw(con))
    return ctx, reconstruct(client, entry_id, ctx.state, ctx.gw, client.bootstrap())


def reconstruct(client: FplClient, entry_id: int, players: pd.DataFrame, next_gw: int, boot: dict) -> TeamState:
    """Return the squad I will carry into `next_gw`.

    `players` must have element, now_cost and cost_change_start (the current snapshot).
    """
    entry, history = client.entry(entry_id), client.entry_history(entry_id)
    if not history["current"]:
        raise NoSquadYet(entry_id)
    transfers = sorted(client.entry_transfers(entry_id), key=lambda move: move["time"])
    chips_by_gw = {chip["event"]: chip["name"] for chip in history["chips"]}
    last_gw = max(row["event"] for row in history["current"])
    base_gw = last_gw - 1 if chips_by_gw.get(last_gw) == "freehit" else last_gw

    squad = [pick["element"] for pick in client.entry_picks(entry_id, base_gw)["picks"]]
    kept = [move for move in transfers if chips_by_gw.get(move["event"]) != "freehit"]
    applied = [move for move in kept if move["event"] > base_gw]
    for move in applied:
        squad[squad.index(move["element_out"])] = move["element_in"]
    bank = next(row["bank"] for row in history["current"] if row["event"] == base_gw)
    paid = [move for move in applied if chips_by_gw.get(move["event"]) != "wildcard"]
    max_free = 1 + boot["game_config"]["rules"]["max_extra_free_transfers"]

    prices = players.set_index("element")
    purchase = _purchase_prices(client, squad, kept, prices, entry["started_event"])
    return TeamState(
        entry_id=entry_id, team_name=entry["name"], based_on_gw=base_gw,
        squad=tuple(SquadPlayer(p, purchase[p], selling_price(purchase[p], int(prices.at[p, "now_cost"]))) for p in squad),
        bank=bank + sum(move["element_out_cost"] - move["element_in_cost"] for move in applied),
        free_transfers=max(free_transfers(history["current"], chips_by_gw, entry["started_event"], max_free) - len(paid), 0),
        chips_available=chips_available(boot["chips"], chips_by_gw, next_gw),
        chips_used=tuple(f"{name} (GW{gw})" for gw, name in sorted(chips_by_gw.items())))


def free_transfers(current: list[dict], chips_by_gw: dict[int, str], started_event: int, max_free: int) -> int:
    """Free transfers available for the GW after the last finished one.

    Normal week: unused transfers roll over (+1 a week, capped). A hit leaves me with 1.
    Wildcard or Free Hit week: saved transfers are kept, with no +1 (FPL rules text).
    """
    free = 1
    for row in sorted(current, key=lambda r: r["event"]):
        if row["event"] > started_event and chips_by_gw.get(row["event"]) not in TRANSFER_CHIPS:
            free = min(max_free, max(free - row["event_transfers"], 0) + 1)
    return free


def chips_available(chip_windows: list[dict], chips_by_gw: dict[int, str], next_gw: int) -> tuple[str, ...]:
    """Chips I can play in `next_gw`, with the GW they expire."""
    available = []
    for chip in chip_windows:
        window = range(chip["start_event"], chip["stop_event"] + 1)
        used = any(name == chip["name"] and gw in window for gw, name in chips_by_gw.items())
        if next_gw in window and not used:
            available.append(f"{chip['name']} (until GW{chip['stop_event']})")
    return tuple(available)


def _purchase_prices(client, squad: list[int], transfers: list[dict], prices: pd.DataFrame, started_event: int) -> dict[int, int]:
    bought = {move["element_in"]: move["element_in_cost"] for move in transfers}

    def first_price(element: int) -> int:
        if started_event == 1:
            return int(prices.at[element, "now_cost"] - prices.at[element, "cost_change_start"])
        rounds = client.element_summary(element)["history"]
        return next(row["value"] for row in rounds if row["round"] >= started_event)

    return {element: bought[element] if element in bought else first_price(element) for element in squad}
