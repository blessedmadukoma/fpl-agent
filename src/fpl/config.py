from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]

LlmProvider = Literal["ollama", "openai"]
DEFAULT_BASE_URLS: dict[LlmProvider, str] = {"ollama": "http://localhost:11434/v1/", "openai": "https://api.openai.com/v1/"}
SWITCH = dict.fromkeys(("1", "true", "yes", "on"), True) | dict.fromkeys(("0", "false", "no", "off"), False)


@dataclass(frozen=True)
class Settings:
    entry_id: int | None
    data_dir: Path
    user_agent: str = "fpl-agent/0.1 (personal research project)"
    current_season: str = "2026-27"
    history_season: str = "2025-26"
    fpl_base_url: str = ""
    team_name: str = ""
    league_name: str = ""

    llm_provider: LlmProvider = "ollama"
    llm_api_key: str = ""
    llm_model: str = "gpt-oss:120b"
    llm_base_url: str = DEFAULT_BASE_URLS["ollama"]
    temperature: float = 0.0
    ask_passcode: str = ""
    owner_passcode: str = ""
    tavily_api_key: str = ""

    langfuse_public_key: str = ""
    langfuse_secret_key: str = ""
    langfuse_base_url: str = ""
    langfuse_tracing_enabled: bool = True

    @property
    def db_path(self) -> Path:
        return self.data_dir / "fpl.duckdb"

    @property
    def raw_dir(self) -> Path:
        """Every API response is saved here, so any result can be reproduced later."""
        return self.data_dir / "raw"

    @property
    def cache_dir(self) -> Path:
        """Downloaded third-party files (historical data, odds)."""
        return self.data_dir / "cache"


def load_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env")

    def read(name: str, default: str = "") -> str:
        return os.getenv(name, default).strip()

    provider, tracing = read("LLM_PROVIDER", "ollama").lower(), read("LANGFUSE_TRACING_ENABLED", "true").lower()
    if provider not in get_args(LlmProvider):
        raise ValueError(f"Invalid LLM_PROVIDER value. Expected one of: {', '.join(get_args(LlmProvider))}.")
    if tracing not in SWITCH:
        raise ValueError(f"Invalid LANGFUSE_TRACING_ENABLED value. Expected one of: {', '.join(map(repr, SWITCH))}.")

    data_dir = Path(os.getenv("FPL_DATA_DIR", PROJECT_ROOT / "data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        entry_id=int(read("FPL_ENTRY_ID") or 0) or None, data_dir=data_dir, current_season=read("CURRENT_SEASON"),
        history_season=read("HISTORY_SEASON"), fpl_base_url=read("FPL_BASE_URL"), team_name=read("FPL_TEAM_NAME"),
        league_name=read("FPL_LEAGUE_NAME"), llm_provider=provider, llm_api_key=read("LLM_API_KEY"),
        llm_model=read("LLM_MODEL"), llm_base_url=read("LLM_BASE_URL") or DEFAULT_BASE_URLS[provider],
        temperature=float(read("TEMPERATURE") or 0), ask_passcode=read("ASK_PASSCODE"),
        owner_passcode=read("OWNER_PASSCODE"), tavily_api_key=read("TAVILY_API_KEY"),
        langfuse_public_key=read("LANGFUSE_PUBLIC_KEY"), langfuse_secret_key=read("LANGFUSE_SECRET_KEY"),
        langfuse_base_url=read("LANGFUSE_BASE_URL"), langfuse_tracing_enabled=SWITCH[tracing])
