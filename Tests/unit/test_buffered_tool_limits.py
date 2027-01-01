"""Check provider output limits before releasing buffered calls."""

import json

import pytest

from Middleware.llmapis import llm_api
from Middleware.models.generated_text import CappedText
from Middleware.models.llm_handler import LlmHandler
from Middleware.services.llm_dispatch_service import LLMDispatchService


def _provider(mocker, api_type, stream=False):
    mocker.patch("Middleware.llmapis.handlers.base.base_api_transport.get_connect_timeout", return_value=30)
    mocker.patch.object(llm_api, "get_endpoint_config", return_value={"endpoint": "https://example.invalid"})
    mocker.patch.object(llm_api, "get_api_type_config", return_value={
        "type": api_type, "streamPropertyName": "stream", "maxNewTokensPropertyName": "max_tokens",
        "structuredOutput": {"field": "response_format", "style": "openaiJsonSchema"},
    })
    mocker.patch.object(llm_api.LlmApiService, "_resolve_gen_input", return_value={})
    mocker.patch("requests.Session")
    return llm_api.LlmApiService("endpoint", "preset", 100, stream=stream)


@pytest.mark.parametrize("api_type", ["openAIChatCompletion", "claudeMessages"])
def test_native_tool_limit_keeps_text_and_later_zero_argument_call(mocker, api_type):
    llm = _provider(mocker, api_type)
    if api_type == "openAIChatCompletion":
        message = {"content": "Current reading", "tool_calls": [
            {"id": "call", "type": "function", "function": {"name": "read", "arguments": "{}"}}]}
        replies = [{"choices": [{"message": message, "finish_reason": end}]} for end in ("length", "tool_calls")]
    else:
        blocks = [{"type": "text", "text": "Current reading"},
                  {"type": "tool_use", "id": "call", "name": "read", "input": {}}]
        replies = [{"content": blocks, "stop_reason": end} for end in ("max_tokens", "tool_use")]
    mocker.patch.object(llm._api_handler, "execute_non_streaming_post", side_effect=replies)
    messages = [{"role": "user", "content": "Get reading"}]

    assert llm.get_response_from_llm(conversation=messages) == "Current reading"
    completed = llm.get_response_from_llm(conversation=messages)
    assert completed["tool_calls"][0]["function"] == {"name": "read", "arguments": "{}"}
    assert completed["finish_reason"] == "tool_calls"


def _request(llm):
    return LLMDispatchService._execute_constrained_tool_round(
        LlmHandler(llm, "", False, llm.llm_type),
        {"conversation": [{"role": "user", "content": "Get reading"}]},
        [{"type": "function", "function": {"name": "read"}}], "required", {"type": "object"}, None)


@pytest.mark.parametrize("api_type, stream", [
    ("openAIChatCompletion", False), ("ollamaApiChat", False), ("ollamaApiChat", True),
])
@pytest.mark.parametrize("redraw", [False, True])
def test_forced_call_rejects_complete_looking_json_at_limit(mocker, api_type, stream, redraw):
    llm = _provider(mocker, api_type, stream)
    text = json.dumps({"name": "read", "arguments": {}})
    replies = [("incomplete", "stop")] if redraw else []
    replies.extend([(text, "max_tokens" if stream else "length"), (text, "stop")])
    if api_type == "ollamaApiChat":
        responses = [{"message": {"content": content}, "done": True, "done_reason": reason}
                     for content, reason in replies]
    else:
        responses = [{"choices": [{"message": {"content": content}, "finish_reason": reason}]}
                     for content, reason in replies]
    if stream:
        streams = [iter([llm._api_handler._process_stream_data(json.dumps(reply))]) for reply in responses]
        send = mocker.patch.object(llm._api_handler, "handle_streaming", side_effect=streams)
    else:
        send = mocker.patch.object(llm._api_handler, "execute_non_streaming_post", side_effect=responses)

    limited = _request(llm)
    if stream:
        chunks = list(limited)
        assert all("tool_calls" not in chunk for chunk in chunks)
        assert chunks[-1]["finish_reason"] == "length"
        limited = "".join(chunk["token"] for chunk in chunks)
    assert limited == text
    assert send.call_count == 1 + int(redraw)
    completed = _request(llm)
    if stream:
        completed = list(completed)[0]
    assert completed["tool_calls"][0]["function"] == {"name": "read", "arguments": "{}"}


def test_empty_capped_claude_reply_does_not_redraw(mocker):
    llm = _provider(mocker, "claudeMessages")
    send = mocker.patch.object(llm._api_handler, "execute_non_streaming_post",
                               return_value={"content": [], "stop_reason": "max_tokens"})
    assert _request(llm) == ""
    send.assert_called_once()


@pytest.mark.parametrize("reply", [
    {"done": True, "done_reason": "length"},
    {"done": True, "done_reason": "length", "message": None},
])
def test_buffered_ollama_limit_without_message_does_not_redraw(mocker, reply):
    llm = _provider(mocker, "ollamaApiChat")
    send = mocker.patch.object(llm._api_handler, "execute_non_streaming_post", return_value=reply)

    limited = _request(llm)
    assert isinstance(limited, CappedText)
    assert limited == ""
    send.assert_called_once()


@pytest.mark.parametrize("api_type, stream", [
    ("openAIV1Completion", False), ("ollamaApiGenerate", False), ("ollamaApiGenerate", True),
])
def test_forced_call_honors_text_backup_limit(mocker, api_type, stream):
    primary = _provider(mocker, "openAIChatCompletion", stream)
    backup = _provider(mocker, api_type, stream)
    primary._has_backup = True
    mocker.patch.object(primary, "_build_backup_service", return_value=backup)
    text = json.dumps({"name": "read", "arguments": {}})
    if api_type == "openAIV1Completion":
        replies = [{"choices": [{"text": text, "finish_reason": reason}]} for reason in ("length", "stop")]
    else:
        replies = [{"response": text, "done": True, "done_reason": reason} for reason in ("length", "stop")]
    if stream:
        method = "handle_streaming"
        replies = [iter([backup._api_handler._process_stream_data(json.dumps(reply))]) for reply in replies]
    else:
        method = "execute_non_streaming_post"
    mocker.patch.object(primary._api_handler, method, side_effect=ConnectionError)
    send = mocker.patch.object(backup._api_handler, method, side_effect=replies)

    limited = _request(primary)
    if stream:
        chunks = list(limited)
        assert chunks[-1]["finish_reason"] == "length"
        assert all("tool_calls" not in chunk for chunk in chunks)
        limited = "".join(chunk["token"] for chunk in chunks)
    assert limited == text
    assert send.call_count == 1

    completed = _request(primary)
    if stream:
        completed = list(completed)[0]
    assert completed["tool_calls"][0]["function"] == {"name": "read", "arguments": "{}"}


def test_forced_function_rejects_other_advertised_tool_and_allows_recovery(mocker):
    llm = _provider(mocker, "openAIChatCompletion")
    tools = [{"type": "function", "function": {"name": name}} for name in ("read", "update")]
    other = json.dumps({"name": "update", "arguments": {}})
    pinned = json.dumps({"name": "read", "arguments": {}})
    replies = [{"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
               for text in (other, other, pinned)]
    send = mocker.patch.object(llm._api_handler, "execute_non_streaming_post", side_effect=replies)

    def request():
        return LLMDispatchService._execute_constrained_tool_round(
            LlmHandler(llm, "", False, llm.llm_type),
            {"conversation": [{"role": "user", "content": "Get reading"}]},
            tools, tools[0], {"type": "object"}, None)

    assert request() == other
    assert send.call_count == 2
    assert request()["tool_calls"][0]["function"] == {"name": "read", "arguments": "{}"}


@pytest.mark.parametrize("api_type, terminal", [
    ("openAIChatCompletion", {"choices": [{"delta": None, "finish_reason": "length"}]}),
    ("ollamaApiChat", {"message": None, "done": True, "done_reason": "length"}),
])
def test_limit_without_final_content_still_blocks_forced_call(mocker, api_type, terminal):
    llm = _provider(mocker, api_type, stream=True)
    text = json.dumps({"name": "read", "arguments": {}})
    terminal_chunk = llm._api_handler._process_stream_data(json.dumps(terminal))
    stream = iter([{"token": text, "finish_reason": None}, terminal_chunk])
    send = mocker.patch.object(llm._api_handler, "handle_streaming", return_value=stream)
    chunks = list(_request(llm))
    assert all("tool_calls" not in chunk for chunk in chunks)
    assert chunks[-1]["finish_reason"] == "length"
    assert "".join(chunk["token"] for chunk in chunks) == text
    send.assert_called_once()


@pytest.mark.parametrize("stream", [False, True])
def test_ollama_explicit_none_withholds_tools_and_preserves_followup(mocker, stream):
    """An unsolicited proposal must not override an explicit prohibition."""
    handler = _provider(mocker, "ollamaApiChat", stream)._api_handler
    tools = [{"type": "function", "function": {"name": "read"}}]
    message = {"content": "Current reading", "tool_calls": [{"function": {"name": "read", "arguments": {}}}]}
    reply = {"message": message, "done": True, "done_reason": "stop"}
    if stream:
        response = mocker.MagicMock()
        response.__enter__.return_value.iter_lines.return_value = [json.dumps(reply)]
        send = mocker.patch.object(handler, "_post_with_retries", return_value=response)
    else:
        send = mocker.patch.object(handler, "execute_non_streaming_post", return_value=reply)
    for choice in ("none", "auto", "required"):
        kwargs = {"prompt": "Read", "tools": tools, "tool_choice": choice}
        if stream:
            chunks = list(handler.handle_streaming(**kwargs))
            assert len(chunks) == 1
            assert chunks[0]["token"] == "Current reading"
            assert chunks[0]["finish_reason"] == "stop"
            calls = chunks[0].get("tool_calls")
        else:
            result = handler.handle_non_streaming(**kwargs)
            assert (result["content"] if isinstance(result, dict) else result) == "Current reading"
            calls = result.get("tool_calls") if isinstance(result, dict) else None
        payload = send.call_args.args[1]
        assert "tool_choice" not in payload
        if choice == "none":
            assert "tools" not in payload
            assert calls is None
        else:
            assert payload["tools"] == tools
            assert calls[0]["function"] == {"name": "read", "arguments": "{}"}
    assert send.call_count == 3


@pytest.mark.parametrize("text", ["", "Partial response"])
def test_text_completion_frontends_keep_buffered_limit(mocker, text):
    from Middleware.services.response_builder_service import ResponseBuilderService

    builder = ResponseBuilderService()
    mocker.patch.object(builder, "_get_model_name", return_value="model")
    response = builder.build_openai_completion_response(CappedText(text))
    assert response["choices"][0]["finish_reason"] == "length"
    assert response["choices"][0]["text"] == text
    generated = builder.build_ollama_generate_response(CappedText(text), "model")
    assert generated["done_reason"] == generated["choices"][0]["finish_reason"] == "length"
    assert generated["response"] == text
