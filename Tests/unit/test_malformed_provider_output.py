"""Check that malformed provider output cannot turn into text or authorize another tool proposal."""

import json

import pytest

from Middleware.llmapis import llm_api
from Middleware.models.generated_text import CappedText
from Middleware.models.llm_handler import LlmHandler
from Middleware.services.cancellation_service import cancellation_service
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.services.response_builder_service import ResponseBuilderService
from Middleware.utilities import recovery_utils


def _provider(mocker, kind, stream=False):
    mocker.patch("requests.Session")
    mocker.patch("Middleware.llmapis.handlers.base.base_api_transport.get_connect_timeout", return_value=30)
    mocker.patch.object(llm_api, "get_endpoint_config", return_value={"endpoint": "https://example.invalid"})
    mocker.patch.object(llm_api, "get_api_type_config", return_value={
        "type": kind, "streamPropertyName": "stream", "maxNewTokensPropertyName": "max_tokens",
    })
    mocker.patch.object(llm_api.LlmApiService, "_resolve_gen_input", return_value={})
    return llm_api.LlmApiService("model", "preset", 100, stream=stream)


def _round(provider, request_id=None):
    return LLMDispatchService._execute_constrained_tool_round(
        LlmHandler(provider, "", False, provider.llm_type), {"prompt": "Read the meter."},
        [{"type": "function", "function": {"name": "read"}}], "required", {"type": "object"}, request_id)


def _reply(kind, text, reason):
    def field(key):
        return {} if text is ... else {key: text}

    if kind == "ollamaApiChat":
        return {"message": field("content"), "done": True, "done_reason": reason}
    if kind == "ollamaApiGenerate":
        return {**field("response"), "done": True, "done_reason": reason}
    if kind == "claudeMessages":
        blocks = [{"type": "text", "text": text}] if isinstance(text, str) else text
        return {"stop_reason": reason, **({} if text is ... else {"content": blocks})}
    payload = field("text") if kind == "openAIV1Completion" else ({} if text is ... else {"message": field("content")})
    return {"choices": [dict(payload, finish_reason=reason)]}


@pytest.mark.parametrize("kind", ["openAIV1Completion", "openAIChatCompletion", "ollamaApiChat",
                                  "ollamaApiGenerate", "claudeMessages"])
@pytest.mark.parametrize("text", [..., None, {"private": "value"}, "Reading"])
@pytest.mark.parametrize("reason", ["length", "max_tokens"])
def test_backup_limit_survives_missing_or_malformed_content(mocker, kind, text, reason):
    primary = _provider(mocker, "openAIChatCompletion")
    backup = _provider(mocker, kind)
    primary._has_backup = True
    mocker.patch.object(primary, "_build_backup_service", return_value=backup)
    mocker.patch.object(primary._api_handler, "execute_non_streaming_post", side_effect=ConnectionError)
    good = '{"name":"read","arguments":{}}'
    send = mocker.patch.object(backup._api_handler, "execute_non_streaming_post",
                               side_effect=[_reply(kind, text, reason), _reply(kind, good, "stop")])
    limited = _round(primary)
    assert isinstance(limited, CappedText)
    builder = ResponseBuilderService()
    mocker.patch.object(builder, "_get_model_name", return_value="model")
    choice = builder.build_openai_chat_completion_response(limited)["choices"][0]
    assert choice["message"] == {"role": "assistant", "content": text if isinstance(text, str) else ""}
    assert choice["finish_reason"] == "length"
    assert send.call_count == 1
    assert _round(primary)["tool_calls"][0]["function"]["name"] == "read"


@pytest.mark.parametrize("kind", ["openAIV1Completion", "openAIChatCompletion", "ollamaApiChat",
                                  "ollamaApiGenerate", "claudeMessages"])
def test_malformed_stream_text_cannot_hide_the_limit(mocker, kind):
    provider = _provider(mocker, kind, stream=True)
    handler = provider._api_handler
    malformed = {"private": "value"}
    if kind == "claudeMessages":
        rows = [{"type": "content_block_delta", "delta": {"type": "text_delta", "text": malformed}},
                {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}}]
    elif kind == "openAIChatCompletion":
        rows = [{"choices": [{"delta": {"content": malformed}, "finish_reason": "length"}]}]
    else:
        rows = [_reply(kind, malformed, "max_tokens")]
    response = mocker.MagicMock()
    prefix = "" if kind.startswith("ollama") else "data: "
    response.__enter__.return_value.iter_lines.return_value = [prefix + json.dumps(row) for row in rows]
    send = mocker.patch.object(handler, "_post_with_retries", return_value=response)
    chunks = list(_round(provider))
    assert chunks[-1]["finish_reason"] == "length"
    assert all(chunk["token"] == "" and "tool_calls" not in chunk for chunk in chunks)
    send.assert_called_once()


def test_capped_claude_reply_keeps_valid_blocks_without_calls(mocker):
    provider = _provider(mocker, "claudeMessages")
    reply = {"stop_reason": "max_tokens", "content": [
        {"type": "text", "text": "Meter "}, {"type": "text", "text": ["invalid"]}, None,
        {"type": "tool_use", "id": "id", "name": "read", "input": {}}, {"type": "text", "text": "value"},
    ]}
    send = mocker.patch.object(provider._api_handler, "execute_non_streaming_post", return_value=reply)
    result = _round(provider)
    assert isinstance(result, CappedText)
    assert result == "Meter value"
    send.assert_called_once()


def test_cancelled_redraw_does_not_restore_text(mocker):
    provider = _provider(mocker, "openAIChatCompletion")
    mocker.patch.object(cancellation_service, "is_cancelled", side_effect=[False, True])
    send = mocker.patch.object(provider, "get_response_from_llm", side_effect=["Available", ""])
    assert _round(provider, "request") == ""
    assert send.call_count == 2


def test_failed_redraw_does_not_restore_a_rejected_structured_proposal(mocker):
    mocker.patch.object(recovery_utils, "_last_report", {})
    provider = _provider(mocker, "openAIChatCompletion")
    other = '{"name":"update","arguments":{}}'
    send = mocker.patch.object(provider, "get_response_from_llm", side_effect=[other, "", "Reading", other])
    assert _round(provider) == ""
    assert _round(provider) == "Reading"
    assert send.call_count == 4


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("timeout", [False, True])
def test_filtered_chat_does_not_dispatch_to_prompt_only_backup(mocker, stream, caplog, timeout):
    from Middleware.models.generated_text import FilteredText

    mocker.patch.object(recovery_utils, "_last_report", {})
    primary = _provider(mocker, "openAIChatCompletion", stream)
    backup = _provider(mocker, "ollamaApiGenerate", stream)
    primary._has_backup = True
    if timeout:
        chat = _provider(mocker, "openAIChatCompletion", stream)
        chat._has_backup = True
        method = "_post_with_retries" if stream else "execute_non_streaming_post"
        attempt = mocker.patch.object(chat._api_handler, method, side_effect=TimeoutError)
        mocker.patch.object(chat, "_build_backup_service", return_value=backup)
    mocker.patch.object(primary, "_build_backup_service", return_value=chat if timeout else backup)
    close = mocker.spy(backup, "close")
    retry = mocker.patch.object(backup, "get_response_from_llm", return_value="")
    call = dict(index=0, id="id", type="function", function=dict(name="read", arguments="{}"))
    message = dict(content="", tool_calls=[call])
    event = {"choices": [{"delta" if stream else "message": message, "finish_reason": "tool_calls"}]}
    if stream:
        response = mocker.MagicMock()
        response.__enter__.return_value.iter_lines.return_value = ["data: " + json.dumps(event)]
        mocker.patch.object(primary._api_handler, "_post_with_retries", return_value=response)
    else:
        mocker.patch.object(primary._api_handler, "execute_non_streaming_post", return_value=event)
    result = primary.get_response_from_llm(conversation=[dict(role="user", content="Meter value?")],
                                           tools=[dict(type="function", function=dict(name="read"))],
                                           tool_choice="none")
    if stream:
        assert list(result) == [{"token": "", "finish_reason": "content_filter"}]
    else:
        assert isinstance(result, FilteredText) and not result
    retry.assert_not_called()
    if timeout:
        assert attempt.call_args.args[1]["messages"][-1]["content"] == "Meter value?"
    close.assert_called_once()
    assert "Tool filtering" in caplog.text and "Meter" not in caplog.text
