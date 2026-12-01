from pathlib import Path

from langfuse import Langfuse
from openai import Omit, OpenAI, omit
from openai.types.chat import ChatCompletionMessage
from openai.types.chat.chat_completion_message_param import ChatCompletionMessageParam
from openai.types.chat.chat_completion_tool_union_param import (
    ChatCompletionToolUnionParam,
)

from fpl.agent.observability import (
    PROMPT_VERSION,
    safe_observation,
    safe_update,
    sanitise_messages,
    sanitise_trace_data,
)
from fpl.config import Settings

SYSTEM_PROMPT_PATH = Path(__file__).parent / "prompts" / \
    f"system-v{PROMPT_VERSION}.md"
REQUEST_TIMEOUT_SECONDS = 120


def load_prompt(prompt_path: Path):
    return prompt_path.read_text(encoding="utf-8").strip()


def message_client(message: str) -> list[ChatCompletionMessageParam]:
    system_prompt = load_prompt(SYSTEM_PROMPT_PATH)

    messages: list[ChatCompletionMessageParam] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": message}
    ]

    return messages


def responses_request(client: OpenAI, model: str, messages: list[ChatCompletionMessageParam],
                      tools: list[ChatCompletionToolUnionParam] | Omit):
    """Send chat messages through the Responses API and return the reply as a chat message."""
    items = []
    for message in messages:
        if message["role"] == "tool":
            items.append({"type": "function_call_output",
                          "call_id": message["tool_call_id"], "output": message["content"]})
            continue
        if message.get("content"):
            items.append({"role": message["role"], "content": message["content"]})
        for call in message.get("tool_calls", ()):
            items.append({"type": "function_call", "call_id": call["id"],
                          "name": call["function"]["name"], "arguments": call["function"]["arguments"]})

    response = client.responses.create(
        model=model,
        input=items,
        tools=omit if tools is omit else [
            {"type": "function", "strict": False, **tool["function"]} for tool in tools],
        store=False,
    )
    calls = [{"id": item.call_id, "type": "function",
              "function": {"name": item.name, "arguments": item.arguments}}
             for item in response.output if item.type == "function_call"]
    reply = ChatCompletionMessage(role="assistant", content=response.output_text or None,
                                  tool_calls=calls or None)
    usage = None if response.usage is None else (response.usage.input_tokens, response.usage.output_tokens)
    return reply, usage


def model_request(settings: Settings, lf_client: Langfuse | None, messages: list[ChatCompletionMessageParam],
                  tools: list[ChatCompletionToolUnionParam] | Omit = omit, private_values: tuple[str, ...] = ()):
    client = OpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=REQUEST_TIMEOUT_SECONDS,
    )

    with safe_observation(lf_client, as_type="generation", name="llm.request",
                          model=settings.llm_model) as generation_span:
        safe_update(generation_span, lambda: {
            "input": {
                "messages": sanitise_messages(messages, private_values),
                "tools": sanitise_trace_data(tools, private_values),
            },
        })

        if settings.llm_provider == "openai":
            reply, usage = responses_request(client, settings.llm_model, messages, tools)
        else:
            response = client.chat.completions.create(
                model=settings.llm_model,
                messages=(messages),
                tools=tools,
                stream=False,
                temperature=settings.temperature
            )
            reply = response.choices[0].message
            usage = None if response.usage is None else (
                response.usage.prompt_tokens, response.usage.completion_tokens)

        safe_update(generation_span, lambda: {
            "output": sanitise_trace_data(reply.model_dump(
                include={"content", "tool_calls"},
                mode="json",
                exclude_none=True,
            ), private_values),
        })

        if usage is not None:
            safe_update(generation_span, lambda: {
                "usage_details": {"input": usage[0], "output": usage[1]},
            })

    return reply
