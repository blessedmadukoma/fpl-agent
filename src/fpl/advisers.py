"""Ask language models on Ollama to choose one of the legal plans for a gameweek."""

from __future__ import annotations

import json
from typing import Literal

import httpx
from pydantic import BaseModel, ValidationError

from fpl.config import Settings
from fpl.options import HORIZON, GameweekOptions, GameweekPlan, PlanPlayer

ADVISERS = {"kimi-k3.1-pro": "Kimi K3.1 Pro", "deepseek-v4.1-flash:1214": "DeepSeek V4.1 Flash", "glm-5.4": "GLM 5.4"}
TIMEOUT_S = 120

Goal = Literal["season", "week"]
GOALS: dict[Goal, str] = {
    "season": "the most points over the rest of the season. Weigh this gameweek against the later value of \
transfers and chips.",
    "week": "the most points in GW{gw}. Later gameweeks do not count for this goal, so a chip or a transfer \
that is kept is worth nothing.",
}
INSTRUCTIONS = """You advise a Fantasy Premier League manager. Choose one plan for GW{gw}.

The goal is {goal}

Decide first if a chip must be played now. A plan with a chip in its name plays that chip now. Every other \
plan keeps all chips. Use only the facts below. Do not use memory for facts about players.

Reply with one JSON object and nothing else:
{{"plan": "A", "captain": "name", "vice_captain": "name", "reason": "at most 40 words, with the reason to play or keep the chips"}}
The captain and the vice-captain must start in the plan that you choose."""


class AdviserError(Exception):
    """The model did not give a usable choice."""


class Choice(BaseModel):
    plan: str
    captain: str
    vice_captain: str
    reason: str


def signature(model: str, goal: Goal) -> str:
    """The name that the page shows and that a saved choice is stored under."""
    return ADVISERS[model] if goal == "season" else f"{ADVISERS[model]}, this gameweek only"


def ask(settings: Settings, model: str, options: GameweekOptions, goal: Goal) -> GameweekPlan:
    try:
        response = httpx.post(
            f"{settings.llm_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json={"model": model, "temperature": settings.temperature,
                  "messages": [{"role": "user", "content": prompt(options, goal)}]},
            timeout=TIMEOUT_S,
        )
        response.raise_for_status()
        return read_choice(response.json()["choices"][0]["message"]["content"], options)
    except httpx.HTTPError as error:
        raise AdviserError(f"{type(error).__name__} from {model}") from error


def prompt(options: GameweekOptions, goal: Goal) -> str:
    plans = "\n\n".join(_describe(letter, plan, options.gw) for letter, plan in _letters(options).items())
    chips = "\n".join(
        f"- {chip.name}: expires after GW{chip.expires_gw}."
        + (f" Expected extra points now: {chip.gain_now:.1f}." if chip.gain_now is not None else "")
        + (f" Highest value: {chip.best_gain:.1f} in GW{chip.best_gw}." if chip.best_gain is not None else "")
        for chip in options.chips) or "- None."
    return (f"{INSTRUCTIONS.format(gw=options.gw, goal=GOALS[goal].format(gw=options.gw))}\n\nFree transfers: {options.free_transfers}.\n"
            f"Chips left:\n{chips}\n\nPlans, with expected points for GW{options.gw}:\n\n{plans}")


def read_choice(text: str, options: GameweekOptions) -> GameweekPlan:
    try:
        choice = Choice.model_validate(json.loads(text[text.index("{"):text.rindex("}") + 1]))
    except (ValueError, ValidationError) as error:
        raise AdviserError("The answer is not the JSON that was asked for") from error

    plan = _letters(options).get(choice.plan.strip().upper())
    if plan is None:
        raise AdviserError("The answer names a plan that does not exist")
    starters = {player.name.casefold(): player for player in plan.xi}
    captain = starters.get(choice.captain.strip().casefold())
    vice_captain = starters.get(choice.vice_captain.strip().casefold())
    if captain is None or vice_captain is None or captain == vice_captain:
        raise AdviserError("The captain or the vice-captain does not start in this plan")
    return plan.model_copy(update={
        "captain": captain.element_id, "vice_captain": vice_captain.element_id, "reason": choice.reason.strip()[:400]})


def _letters(options: GameweekOptions) -> dict[str, GameweekPlan]:
    return {chr(ord("A") + number): plan for number, plan in enumerate(options.plans)}


def _describe(letter: str, plan: GameweekPlan, gw: int) -> str:
    lines = [f"{letter}. {plan.title}: {plan.expected_points:.1f} points with captain {plan.player(plan.captain).name}."]
    if plan.chip == "freehit":
        lines.append("The normal squad comes back next gameweek. Free transfers are kept.")
    elif plan.buys:
        lines.append(f"Sell {', '.join(plan.sells)}. Buy {', '.join(plan.buys)}. "
                     f"Gain against no transfer, GW{gw} to GW{min(gw + HORIZON - 1, 38)}: {plan.horizon_gain:.1f} points.")
    lines.append(f"Starts: {', '.join(map(_player, plan.xi))}.")
    lines.append(f"Bench, in order: {', '.join(map(_player, plan.bench))}.")
    return "\n".join(lines)


def _player(player: PlanPlayer) -> str:
    news = f", {player.news}" if player.news else ""
    return f"{player.name} ({player.club}, {player.position}, {player.expected_points:.1f}{news})"
