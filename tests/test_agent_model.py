"""Exercise real model-request instrumentation with an in-memory API client."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from openai.types.chat import ChatCompletionMessage

from fpl.agent import model
from fpl.config import Settings


@pytest.mark.parametrize("usage", [
    None,
    SimpleNamespace(prompt_tokens=12, completion_tokens=5),
    SimpleNamespace(prompt_tokens=0, completion_tokens=0),
])
def test_generation_records_filtered_copies_and_real_usage(tmp_path, monkeypatch, fake_langfuse, usage):
    settings = Settings(entry_id=None, data_dir=tmp_path, llm_model="fixture-model")
    messages = [
        {"role": "system", "content": "Local system prompt"},
        {"role": "user", "content": "Private Team: secret-token"},
        {"role": "tool", "content": '{"team_name":"Private Team","bank_in_tenths":10}'},
    ]
    tools = [{"type": "function", "function": {"name": "get_my_team"}}]
    original = deepcopy(messages)
    reply = ChatCompletionMessage(role="assistant", content="Private Team has £1.0m.",
                                  reasoning="Reasoning must not be recorded.")
    api = MagicMock()
    api.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=reply)], usage=usage)
    monkeypatch.setattr(model, "OpenAI", lambda **kwargs: api)

    returned = model.model_request(
        settings, fake_langfuse, messages, tools,
        private_values=("Private Team", "secret-token"),
    )
    assert returned is reply
    assert messages == original
    assert api.chat.completions.create.call_args.kwargs["messages"] is messages
    assert api.chat.completions.create.call_args.kwargs["tools"] is tools
    generation = fake_langfuse.observations[0]
    assert generation.parameters["model"] == "fixture-model"
    assert generation.parameters["as_type"] == "generation"
    recorded = {key: value for update in generation.updates for key, value in update.items()}
    assert recorded["input"]["messages"][1]["content"] == "[REDACTED]: [REDACTED]"
    assert "team_name" not in recorded["input"]["messages"][2]["content"]
    assert recorded["output"] == {"content": "[REDACTED] has £1.0m."}
    if usage is None:
        assert "usage_details" not in recorded
    else:
        assert recorded["usage_details"] == {
            "input": usage.prompt_tokens, "output": usage.completion_tokens,
        }
    assert generation.closed


def test_generation_keeps_tool_requests_without_leaking_private_arguments(tmp_path, monkeypatch, fake_langfuse):
    settings = Settings(entry_id=None, data_dir=tmp_path)
    reply = ChatCompletionMessage(role="assistant", content=None, tool_calls=[{
        "id": "call", "type": "function", "function": {
            "name": "get_player_summary", "arguments": '{"entry_id":1234567,"element_id":109}',
        },
    }])
    api = MagicMock()
    api.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=reply)], usage=None)
    monkeypatch.setattr(model, "OpenAI", lambda **kwargs: api)

    assert model.model_request(settings, fake_langfuse, []) is reply
    output = fake_langfuse.observations[0].updates[1]["output"]
    assert "content" not in output
    assert output["tool_calls"][0]["function"]["arguments"] == '{"element_id": 109}'
    assert reply.tool_calls[0].function.arguments == '{"entry_id":1234567,"element_id":109}'


def test_model_request_stops_waiting_after_the_timeout(tmp_path, monkeypatch, fake_langfuse):
    settings = Settings(entry_id=None, data_dir=tmp_path, llm_model="fixture-model")
    reply = ChatCompletionMessage(role="assistant", content="Hello.")
    api = MagicMock()
    api.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=reply)], usage=None)
    client_options = {}

    def client(**kwargs):
        client_options.update(kwargs)
        return api

    monkeypatch.setattr(model, "OpenAI", client)

    model.model_request(settings, fake_langfuse, [{"role": "user", "content": "Hi"}])

    assert client_options["timeout"] == model.REQUEST_TIMEOUT_SECONDS == 120


def openai_api(monkeypatch, output, output_text):
    api = MagicMock()
    api.responses.create.return_value = SimpleNamespace(
        output=output, output_text=output_text,
        usage=SimpleNamespace(input_tokens=30, output_tokens=4))
    monkeypatch.setattr(model, "OpenAI", lambda **kwargs: api)
    return api


def test_openai_sends_the_chat_history_through_the_responses_api(tmp_path, monkeypatch, fake_langfuse):
    settings = Settings(entry_id=None, data_dir=tmp_path, llm_provider="openai")
    call = {"id": "call_1", "type": "function", "function": {"name": "get_my_team", "arguments": "{}"}}
    messages = [
        {"role": "system", "content": "Prompt"},
        {"role": "user", "content": "Bank?"},
        {"role": "assistant", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "call_1", "content": '{"bank_in_tenths": 48}'},
    ]
    function = {"name": "get_my_team", "description": "Team.", "parameters": {"type": "object"}}
    api = openai_api(monkeypatch, [
        SimpleNamespace(type="reasoning"),
        SimpleNamespace(type="function_call", call_id="call_2", name="get_my_team", arguments="{}"),
    ], "")

    reply = model.model_request(settings, fake_langfuse, messages, [{"type": "function", "function": function}])

    sent = api.responses.create.call_args.kwargs
    assert sent["input"] == [
        {"role": "system", "content": "Prompt"},
        {"role": "user", "content": "Bank?"},
        {"type": "function_call", "call_id": "call_1", "name": "get_my_team", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_1", "output": '{"bank_in_tenths": 48}'},
    ]
    assert sent["tools"] == [{"type": "function", "strict": False, **function}]
    assert sent["store"] is False
    assert "temperature" not in sent
    api.chat.completions.create.assert_not_called()
    assert reply.content is None
    assert (reply.tool_calls[0].id, reply.tool_calls[0].function.name) == ("call_2", "get_my_team")
    recorded = {key: value for update in fake_langfuse.observations[0].updates for key, value in update.items()}
    assert recorded["usage_details"] == {"input": 30, "output": 4}


def test_openai_text_reply_ends_the_turn(tmp_path, monkeypatch, fake_langfuse):
    settings = Settings(entry_id=None, data_dir=tmp_path, llm_provider="openai")
    openai_api(monkeypatch, [SimpleNamespace(type="message")], "You have £4.8m.")

    reply = model.model_request(settings, fake_langfuse, [{"role": "user", "content": "Bank?"}])
    assert reply.content == "You have £4.8m."
    assert reply.tool_calls is None
