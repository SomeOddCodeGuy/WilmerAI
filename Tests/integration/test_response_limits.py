"""Check output limits through workflow chat routes and frontend formatters."""

import json

import pytest

from Middleware.common import instance_global_variables
from Middleware.llmapis.handlers.impl.openai_api_handler import OpenAiApiHandler


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/api/chat"])
@pytest.mark.parametrize("stream", [False, True])
def test_chat_continues_through_empty_and_partial_capped_responses(client, mocker, path, stream):
    """Preserve available prose and terminal status across turns of one discussion."""
    mocker.patch.object(instance_global_variables, "USERS", ["chat-ui"])
    mocker.patch("Middleware.workflows.managers.workflow_manager.LockingService")
    mocker.patch("Middleware.workflows.processors.workflows_processor.LockingService")
    mocker.patch("Middleware.workflows.handlers.impl.specialized_node_handler.LockingService")
    mocker.patch("Middleware.workflows.managers.workflow_manager.LlmHandlerService")
    provider = object.__new__(OpenAiApiHandler)
    history = [{"role": "system", "content": "[DiscussionId]existing[/DiscussionId]"}]
    turns = [("Read the meter.", "", "length"),
             ("What units?", "The units are kWh.", "max_tokens"),
             ("What time?", "Noon.", "stop")]

    def respond(context, **kwargs):
        assert context.discussion_id == "existing"
        user_turns = [message["content"] for message in context.messages if message["role"] == "user"]
        assert [turn.removeprefix("User: ") for turn in user_turns] == [
            turn["content"] for turn in history if turn["role"] == "user"
        ]
        message = {"content": answer}
        if reason != "stop":
            message["tool_calls"] = [{"function": {"name": "read", "arguments": "{}"}}]
        choice = {"delta" if stream else "message": message, "finish_reason": reason}
        reply = {"choices": [choice]}
        if stream:
            return (provider._process_stream_data(line) for line in [json.dumps(reply)])
        return provider._parse_non_stream_response(reply)

    dispatch = mocker.patch("Middleware.services.llm_dispatch_service.LLMDispatchService.dispatch",
                            side_effect=respond)
    for question, answer, reason in turns:
        history.append({"role": "user", "content": question})
        response = client.post(path, json={"messages": history, "stream": stream, "model": "general"})
        assert response.status_code == 200
        expected = "stop" if reason == "stop" else "length"
        if stream:
            lines = [line for line in response.get_data(as_text=True).splitlines() if line]
            if path == "/api/chat":
                events = [json.loads(line) for line in lines]
                assert [event["done_reason"] for event in events if event["done"]] == [expected]
                messages = [event["message"] for event in events]
            else:
                assert lines[-1] == "data: [DONE]"
                events = [json.loads(line.removeprefix("data: "))["choices"][0] for line in lines[:-1]]
                assert [event["finish_reason"] for event in events if event["finish_reason"]] == [expected]
                messages = [event["delta"] for event in events]
            assert "".join(message.get("content", "") for message in messages) == answer
            assert all("tool_calls" not in message for message in messages)
        else:
            if path == "/api/chat":
                result = response.json
                assert result["done"] and result["done_reason"] == expected
            else:
                result = response.json["choices"][0]
                assert result["finish_reason"] == expected
            assert result["message"] == {"role": "assistant", "content": answer}
        history.append({"role": "assistant", "content": answer})
    assert dispatch.call_count == len(turns)
