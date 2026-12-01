# ADR-0012: The openai provider uses the Responses API

- Status: Accepted
- Date: 2026-12-01
- Source: the change that added the Responses API for the `openai` provider

## Context

`LLM_PROVIDER` selects `ollama` or `openai`. GPT reasoning models, such as `gpt-6.1-sol`, reject function tools on the chat completions API at every reasoning effort. They also reject `temperature`.

## Decision

With `openai`, `model_request` sends the chat history through the Responses API and returns the reply as a chat message. Ollama still uses chat completions. The Responses API request sends no temperature and sets `store=False`, so each request sends the full history and OpenAI keeps no team data.

### Where this applies

Each entry gives the file, the symbol and the line of code that the reason was attached to. The reason under it is in its original words.

- `src/fpl/agent/model.py` › `model_request` › `if settings.llm_provider == "openai":`
  - GPT reasoning models accept tools only through the Responses API, without temperature.
- `src/fpl/agent/model.py` › `responses_request` › `store=False,`
  - Do not keep team data on OpenAI's servers; each request sends the full history.
- `src/fpl/cli.py` › `cmd_eval` › `"temperature": None if settings.llm_provider == "openai" else settings.temperature`
  - The openai provider does not send a temperature.

## Consequences

- `TEMPERATURE` has no effect with `openai`, so `openai` runs are not at temperature 0. An evaluation manifest records no temperature for them, and the web pages show "n/a".
- The Responses API has no stored conversation here. A long run sends more input tokens than a stored conversation would.
