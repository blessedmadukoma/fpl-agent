"""Private, optional Langfuse tracing that does not control FPL execution."""

import hashlib
import json
import logging
from contextlib import contextmanager, nullcontext
from pathlib import Path

from langfuse import get_client, propagate_attributes

from fpl.config import PROJECT_ROOT, Settings, load_settings
from fpl.evals.snapshot import git_metadata, read_manifest

logger = logging.getLogger(__name__)
PROMPT_NAME = "fpl-system"
PROMPT_VERSION = 3
FILTERED = "[filtered: unexpected tracing data]"
PRIVATE_KEYS = frozenset({
    "team_name", "entry_id", "api_key", "secret_key", "public_key", "llm_api_key", "langfuse_public_key",
    "langfuse_secret_key", "snapshot_dir", "database_path", "data_dir", "raw_dir", "cache_dir",
})


@contextmanager
def _must_work(failure: str):
    """Replace an SDK error, because its text can hold credentials."""
    try:
        yield
    except Exception:
        raise RuntimeError(failure) from None


def smoke_test() -> None:
    """Explicitly check configuration, authentication and smoke-trace export."""
    settings = load_settings()
    if not settings.langfuse_tracing_enabled:
        raise RuntimeError("Tracing is disabled; enable it before the smoke test.")
    langfuse = get_tracing_client(settings)
    if langfuse is None:
        raise RuntimeError("Langfuse is unavailable; check the tracing configuration.")
    with _must_work("Langfuse authentication check failed."):
        authenticated = langfuse.auth_check()
    if not authenticated:
        raise RuntimeError("Authentication failed. Please check your credentials and host.")
    with _must_work("Langfuse smoke trace could not be recorded."):
        with langfuse.start_as_current_observation(as_type="span", name="fpl.trace-smoke") as span:
            span.update(input="hello", output="connection works")
        langfuse.flush()
    print("Langfuse smoke test flushed; verify fpl.trace-smoke in the dashboard.")


def private_values_for_run(settings: Settings, snapshot_dir: Path) -> tuple[str, ...]:
    """Credentials, local paths and frozen team identifiers to redact, longest first."""
    try:
        team = json.loads((snapshot_dir / "team.json").read_text(encoding="utf-8"))
        team = team if isinstance(team, dict) else {}
    except (OSError, ValueError):
        logger.warning("Frozen team details unavailable for tracing redaction.")
        team = {}
    return _longest_first((
        settings.llm_api_key if settings.llm_api_key != "ollama" else "", settings.langfuse_public_key,
        settings.langfuse_secret_key, settings.entry_id, team.get("entry_id"), team.get("team_name"),
        snapshot_dir.resolve(), settings.data_dir.resolve(), PROJECT_ROOT, Path.home()))


def _longest_first(values) -> tuple[str, ...]:
    return tuple(sorted({str(value) for value in values or () if value}, key=lambda value: (-len(value), value)))


def _filter(value, private_values):
    """Copy the value without private keys and known private values."""
    if isinstance(value, dict):
        cleaned = {}
        for key, nested in value.items():
            if isinstance(key, str) and key.lower() in PRIVATE_KEYS:
                continue
            if key == "content" and value.get("role") == "tool":
                nested = (_filter_json(nested, private_values, "[filtered: unparseable tool content]")
                          if isinstance(nested, str) else
                          _filter(nested, private_values) if isinstance(nested, (dict, list)) else FILTERED)
            elif key == "arguments" and isinstance(nested, str):
                nested = _filter_json(nested, private_values, "[filtered: unparseable tool arguments]")
            else:
                nested = _filter(nested, private_values)
            cleaned[key] = nested
        return cleaned
    if isinstance(value, (list, tuple)):
        return [_filter(item, private_values) for item in value]
    if isinstance(value, str):
        for private in private_values:
            value = value.replace(private, "[REDACTED]")
        return value
    return value if value is None or isinstance(value, (int, float)) else FILTERED


def _filter_json(text: str, private_values, placeholder: str) -> str:
    try:
        parsed = json.loads(text)
    except ValueError:
        return placeholder
    return json.dumps(_filter(parsed, private_values)) if isinstance(parsed, (dict, list)) else placeholder


def sanitise_trace_data(value, private_values=()):
    """Filter a tracing copy without changing the application data."""
    return _filter(value, _longest_first(private_values))


def sanitise_messages(messages: list, private_values=()) -> list[dict]:
    """A filtered copy of the messages. The data sent to the model stays as it is."""
    return [sanitise_trace_data(message, private_values) if isinstance(message, dict) else {"content": FILTERED}
            for message in messages]


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def build_run_metadata(manifest, system_prompt, team_tools, session_id, model, provider, run_kind="manual",
                       case_id=None, run_id=None, prompt_name=None, prompt_version=None) -> dict[str, str]:
    """Build reproducibility metadata for a single question/run."""
    git = git_metadata()
    known = {
        "snapshot_id": manifest.get("snapshot_id"), "db_hash": manifest.get("files", {}).get("database", {}).get("sha256"),
        "season": manifest.get("season"), "gw": manifest.get("gw"), "code_commit": git["commit"],
        "code_dirty": {True: "true", False: "false"}.get(git["dirty"]), "model": model, "provider": provider,
        "prompt_name": prompt_name, "prompt_version": prompt_version,
    }
    optional = {"run_id": run_id, "case_id": case_id}
    return {
        "source": "snapshot",
        **{key: "unknown" if value is None else str(value) for key, value in known.items()},
        "prompt_hash": _sha256(system_prompt),
        "tools_hash": _sha256(json.dumps(team_tools, sort_keys=True, separators=(",", ":"))),
        "session_id": str(session_id), "run_kind": run_kind,
        **{key: str(value) for key, value in optional.items() if value is not None},
    }


def validate_prompt(local_prompt: str, candidate):
    """Keep the prompt reference only when its text matches local inference text."""
    if candidate.is_fallback or candidate.prompt.strip() != local_prompt.strip():
        logger.warning("Langfuse prompt does not match local text; skipping its trace link.")
        return None
    return candidate


def get_matching_prompt(lf_client, local_prompt: str):
    """Fetch one pinned reference; lookup failure never replaces the local prompt."""
    if lf_client is None:
        return None
    try:
        return validate_prompt(local_prompt, lf_client.get_prompt(
            PROMPT_NAME, version=PROMPT_VERSION, type="text", max_retries=0, fetch_timeout_seconds=2))
    except Exception:
        logger.warning("Langfuse prompt lookup failed; using the local prompt without a link.")
        return None


def get_tracing_client(settings: Settings):
    """Initialise optional tracing; authentication checks belong to smoke_test."""
    if not settings.langfuse_tracing_enabled:
        return None
    if not settings.langfuse_public_key or not settings.langfuse_secret_key:
        logger.warning("Langfuse credentials missing; tracing is disabled.")
        return None
    try:
        return get_client()
    except Exception:
        logger.warning("Langfuse client initialisation failed; tracing is disabled.")
        return None


@contextmanager
def _safe_context(create_manager, operation: str):
    """Guard SDK entry/exit without suppressing failures in the caller's work."""
    manager = value = None
    try:
        candidate = create_manager()
        value = candidate.__enter__()
        manager = candidate
    except Exception:
        logger.warning("Langfuse %s setup failed; continuing without it.", operation)
    try:
        yield value
    except BaseException as error:
        if operation == "observation":
            safe_update(value, level="ERROR", status_message=type(error).__name__)
        raise
    finally:
        if manager is not None:
            try:
                manager.__exit__(None, None, None)
            except Exception:
                logger.warning("Langfuse %s cleanup failed; traces may be incomplete.", operation)


def safe_observation(client, **parameters):
    """Return a guarded SDK context, yielding None when tracing is unavailable."""
    if client is None:
        return nullcontext()
    return _safe_context(lambda: client.start_as_current_observation(**parameters), "observation")


def safe_attributes(client, **attributes):
    """Guard the SDK propagation context, including its entry and exit."""
    if client is None:
        return nullcontext()
    return _safe_context(lambda: propagate_attributes(**attributes), "attributes")


def safe_update(span, build_fields=dict, **fields) -> None:
    """Protect both lazy payload preparation and recording; never log raw failures."""
    if span is None:
        return
    try:
        span.update(**fields, **build_fields())
    except Exception:
        logger.warning("Langfuse observation update failed; continuing without it.")


def safe_run_metadata(snapshot_dir: Path, **fields) -> dict[str, str]:
    """Metadata preparation is optional and must not stop the agent."""
    try:
        return build_run_metadata(read_trace_manifest(snapshot_dir), **fields)
    except Exception:
        logger.warning("Trace metadata preparation failed; continuing without it.")
        return {}


def read_trace_manifest(snapshot_dir: Path) -> dict:
    """Read optional tracing metadata; tool execution still validates the snapshot."""
    try:
        return read_manifest(snapshot_dir)
    except (OSError, ValueError, AttributeError):
        logger.warning("Snapshot manifest unavailable for trace metadata.")
        return {}


def safe_flush(client) -> None:
    """Flush buffered events, warning on failure without stopping the answer."""
    if client is None:
        return
    try:
        client.flush()
    except Exception:
        logger.warning("Langfuse flush failed; traces may be incomplete.")
