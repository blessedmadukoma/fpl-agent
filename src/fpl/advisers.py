"""Ask language models on Ollama to choose one of the legal plans for a gameweek."""

from __future__ import annotations

import httpx
from pydantic import BaseModel, ValidationError

from fpl.config import Settings
from fpl.options import HORIZON, GameweekOptions, GameweekPlan, Goal, MovePlayer, PlanPlayer

ADVISERS = {"kimi-k3.1-pro": "Kimi K3.1 Pro", "deepseek-v4.1-flash:1214": "DeepSeek V4.1 Flash", "glm-5.4": "GLM 5.4"}
TIMEOUT_S = 120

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
{{"plan": "A", "captain": "name", "vice_captain": "name", "reason": "at most 50 words: why this plan, with the opponents that matter, and why to play or keep the chips"}}
The reader does not see the letters, so name a plan by its title in the reason.
The captain and the vice-captain must start in the plan that you choose."""


class AdviserError(Exception):
    """The model did not give a usable choice."""


class Choice(BaseModel):
    plan: str
    captain: str
    vice_captain: str
    reason: str


def ask(settings: Settings, model: str, options: GameweekOptions, goal: Goal) -> GameweekPlan:
    return read_choice(ask_json(settings, model, prompt(options, goal)), options)


def ask_json(settings: Settings, model: str, question: str) -> str:
    """Send one question and return the JSON object in the answer."""
    try:
        response = httpx.post(
            f"{settings.llm_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {settings.llm_api_key}"},
            json={"model": model, "temperature": settings.temperature, "messages": [{"role": "user", "content": question}]},
            timeout=TIMEOUT_S,
        )
        response.raise_for_status()
        text = response.json()["choices"][0]["message"]["content"]
        return text[text.index("{"):text.rindex("}") + 1]
    except httpx.HTTPError as error:
        raise AdviserError(f"{type(error).__name__} from {model}") from error
    except ValueError as error:
        raise AdviserError(f"No JSON from {model}") from error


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
        choice = Choice.model_validate_json(text)
    except ValidationError as error:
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
        lines += [f"Sell {_matches(move.sell)}. Buy {_matches(move.buy)}." for move in plan.moves]
        lines.append(f"Gain against no transfer, GW{gw} to GW{min(gw + HORIZON - 1, 38)}: {plan.horizon_gain:.1f} points.")
    lines.append(f"Starts: {', '.join(map(_player, plan.xi))}.")
    lines.append(f"Bench, in order: {', '.join(map(_player, plan.bench))}.")
    return "\n".join(lines)


def _matches(player: MovePlayer) -> str:
    matches = ", ".join(f"GW{match.gw} {match.opponent} {match.expected_points:.1f}" for match in player.matches)
    return f"{player.name} ({player.club}: {matches}{_news(player)})"


def _player(player: PlanPlayer) -> str:
    return f"{player.name} ({player.club}, {player.position}, {player.fixture}, {player.expected_points:.1f}{_news(player)})"


def _news(player: PlanPlayer | MovePlayer) -> str:
    return f", {player.news}" if player.news else ""
