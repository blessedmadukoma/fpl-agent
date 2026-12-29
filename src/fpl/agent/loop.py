import json
import logging
import uuid
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from fpl.agent.model import message_client, model_request
from fpl.agent.observability import (
    get_matching_prompt, get_tracing_client, private_values_for_run, safe_attributes, safe_flush, safe_observation,
    safe_run_metadata, safe_update, sanitise_trace_data,
)
from fpl.agent.schemas import Horizon
from fpl.agent.service import TOOL_REGISTRY, run_tool, tool_definitions
from fpl.config import Settings

logger = logging.getLogger(__name__)

MAX_REJECTED_CALLS = 1
MAX_MODEL_CALLS = 4


def rejection_message(error: ValidationError) -> str:
    """Tell the model which arguments a tool rejected, so that it can call the tool again."""
    problems = [{"argument": ".".join(map(str, detail["loc"])) or "arguments", "problem": detail["msg"]}
                for detail in error.errors()]
    return json.dumps({"error": "invalid arguments", "problems": problems,
                       "next_step": "Correct the arguments and call the tool again."})


def agent_loop(settings: Settings, user_prompt: str, snapshot_dir: Path, tool_calls: list[dict] | None = None,
               run_id: str | None = None, case_id: str | None = None, trace_context: dict | None = None,
               horizon: int | None = None) -> str:
    """Let the model call tools on the snapshot until it answers. The caller can fix the horizon of every tool."""
    if horizon is not None:
        horizon = TypeAdapter(Horizon).validate_python(horizon)
    snapshot_dir = Path(snapshot_dir)
    langfuse, private_values = get_tracing_client(settings), ()
    if langfuse is not None:
        try:
            private_values = private_values_for_run(settings, snapshot_dir)
        except Exception:
            logger.warning("Trace redaction setup failed; tracing is disabled for this run.")
            langfuse = None

    def record(span, field: str, value) -> None:
        safe_update(span, lambda: {field: sanitise_trace_data(value, private_values)})

    try:
        with safe_observation(langfuse, as_type="span", name="fpl-ask") as root_span:
            if root_span is None:
                langfuse = None
            record(root_span, "input", user_prompt)
            if trace_context is not None:
                trace_context["trace_id"] = _trace_id(root_span)

            messages = message_client(message=user_prompt)
            tools, horizon_tools = _tools(horizon)
            prompt = get_matching_prompt(langfuse, messages[0]["content"])
            session_id = run_id or str(uuid.uuid4())
            metadata = {} if langfuse is None else safe_run_metadata(
                snapshot_dir, system_prompt=messages[0]["content"], session_id=session_id, model=settings.llm_model,
                provider=settings.llm_provider, team_tools=tools, run_id=run_id, case_id=case_id,
                run_kind="manual" if case_id is None else "evaluation",
                prompt_name=prompt and prompt.name, prompt_version=prompt and prompt.version)
            safe_update(root_span, metadata=metadata)

            def call_tool(call, log: dict) -> str:
                """Run one tool and return its result, or the reasons why its arguments were rejected."""
                name = call.function.name
                if name not in {tool["function"]["name"] for tool in tools}:
                    raise ValueError(f"Tool '{name}' is not allowed")
                arguments = json.loads(call.function.arguments)
                if name in horizon_tools and isinstance(arguments, dict):
                    arguments["horizon"] = horizon
                log["arguments"] = arguments
                try:
                    TOOL_REGISTRY[name][0].model_validate(arguments)
                except ValidationError as error:
                    rejected.append(call.id)
                    if len(rejected) > MAX_REJECTED_CALLS:
                        raise
                    log |= {"status": "rejected", "error_type": type(error).__name__}
                    return rejection_message(error)
                with safe_observation(langfuse, as_type="tool", name=f"tool-{name}") as tool_span:
                    record(tool_span, "input", arguments)
                    result = run_tool(snapshot_dir, name, arguments)
                    log |= {"result": result.model_dump(mode="json"), "status": "completed"}
                    record(tool_span, "output", log["result"])
                return result.model_dump_json()

            rejected = []
            with safe_attributes(langfuse, session_id=session_id, metadata=metadata, prompt=prompt):
                for _ in range(MAX_MODEL_CALLS):
                    response = model_request(settings, lf_client=langfuse, messages=messages, tools=tools,
                                             private_values=private_values)
                    if not response.tool_calls:
                        if not (response.content or "").strip():
                            raise RuntimeError("No valid response from model")
                        record(root_span, "output", response.content)
                        return response.content

                    messages.append(response.model_dump(include={"role", "content", "tool_calls"}, exclude_none=True))
                    for call in response.tool_calls:
                        log = {"tool_call_id": call.id, "name": call.function.name, "raw_arguments": call.function.arguments,
                               "arguments": None, "status": "requested"}
                        if tool_calls is not None:
                            tool_calls.append(log)
                        try:
                            content = call_tool(call, log)
                        except Exception as error:
                            log |= {"status": "error", "error_type": type(error).__name__}
                            raise
                        messages.append({"role": "tool", "tool_call_id": call.id, "content": content})
                raise RuntimeError("Max model calls reached without a valid response")
    finally:
        safe_flush(langfuse)


def _trace_id(span) -> str | None:
    try:
        return span.trace_id if isinstance(span.trace_id, str) else None
    except Exception:
        return None


def _tools(horizon: int | None) -> tuple[list[dict], set[str]]:
    """The tool definitions, and the names of the tools whose horizon the application fixes."""
    tools, fixed = tool_definitions(), set()
    for function in (tool["function"] for tool in tools):
        properties = function["parameters"].get("properties", {})
        if horizon is not None and "horizon" in properties:
            properties["horizon"] |= {"enum": [horizon], "default": horizon}
            fixed.add(function["name"])
    return tools, fixed
