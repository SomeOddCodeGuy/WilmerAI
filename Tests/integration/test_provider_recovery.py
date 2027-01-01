"""Exercise reply recovery through the workflow and chat clients with synthetic provider output."""

import json
import logging
from pathlib import Path

import pytest

from Middleware.common import instance_global_variables as state
from Middleware.llmapis import llm_api
from Middleware.llmapis.handlers.base.base_api_transport import BaseApiTransport
from Middleware.services import llm_service
from Middleware.utilities import config_utils, file_utils, recovery_utils
from Middleware.workflows.handlers.impl import context_compactor_handler as compactor
from Middleware.workflows.managers.workflow_manager import WorkflowManager


_TOOLS = [{"type": "function", "function": {"name": name}} for name in ("read", "update")]


@pytest.fixture
def chat(memory_example, client, mocker, monkeypatch):
    monkeypatch.setattr(state, "USERS", ["chat-ui"])
    monkeypatch.setattr(recovery_utils, "_last_report", {})
    history = [{"role": "system", "content": "[DiscussionId]meter[/DiscussionId]"}]
    mocker.patch("requests.Session")

    def send(question, choice, stream, replies):
        history.append({"role": "user", "content": question})

        def post(handler, url, payload, *args, **kwargs):
            assert question in payload["messages"][-1]["content"]
            answer = replies.pop(0)
            if isinstance(answer, Exception):
                raise answer
            text, call, reason = answer
            message = {"content": text}
            if call:
                message["tool_calls"] = [{"index": 0, "id": "id", "type": "function",
                                          "function": {"name": call, "arguments": "{}"}}]
            response = mocker.MagicMock()
            if stream:
                chunks = []
                if isinstance(text, list):
                    chunks = [({"content": part}, None) for part in text]
                    message["content"] = ""
                response.__enter__.return_value.iter_lines.return_value = [
                    "data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": end}]})
                    for delta, end in [({"role": "assistant"}, None), *chunks, (message, None), ({}, reason)]]
            else:
                response.json.return_value = {"choices": [{"message": message, "finish_reason": reason}]}
            return response

        monkeypatch.setattr(BaseApiTransport, "_post_with_retries", post)
        response = client.post("/v1/chat/completions", json=dict(
            messages=history, stream=stream, model="general", tools=_TOOLS, tool_choice=choice))
        assert response.status_code == 200
        if stream:
            lines = [line for line in response.get_data(as_text=True).splitlines() if line]
            assert lines[-1] == "data: [DONE]"
            events = [json.loads(line.removeprefix("data: "))["choices"][0] for line in lines[:-1]]
            reasons = [event["finish_reason"] for event in events if event["finish_reason"]]
            assert len(reasons) == 1
            reason = reasons[0]
            messages = [event["delta"] for event in events]
        else:
            result = response.json["choices"][0]
            messages, reason = [result["message"]], result["finish_reason"]
        text = "".join(message.get("content") or "" for message in messages)
        calls = [call["function"]["name"] for message in messages for call in message.get("tool_calls", [])]
        assert not replies
        history.append({"role": "assistant", "content": text})
        return text, reason, calls

    return send


@pytest.mark.parametrize("stream", [False, True])
def test_prohibited_calls_are_distinct_from_intentional_empty_and_limits(chat, stream, caplog, monkeypatch):
    caplog.set_level(logging.ERROR)
    prohibited = ("", "update", "tool_calls")
    assert chat("Read meter", "none", stream, [("", None, "stop")]) == ("", "stop", [])
    assert chat("Any units?", "none", stream, [("", "read", "length")]) == ("", "length", [])
    assert chat("What reading?", "none", stream, [("4 kWh", "read", "tool_calls")]) == ("4 kWh", "stop", [])
    assert not caplog.records
    for question in ("First sample", "Second sample"):
        assert chat(question, "none", stream, [prohibited]) == ("", "content_filter", [])
    assert len(caplog.records) == 1 and "tool" in caplog.text.lower()
    assert "sample" not in caplog.text and "update" not in caplog.text
    assert chat("Next sample", "none", stream, [("5 kWh", None, "stop")]) == ("5 kWh", "stop", [])

    original = llm_api.get_endpoint_config

    def with_backup(name):
        endpoint = original(name)
        return endpoint if name == "General-Reasoning-Endpoint" else dict(
            endpoint, backupEndpointName="General-Reasoning-Endpoint")

    monkeypatch.setattr(llm_api, "get_endpoint_config", with_backup)
    caplog.clear()
    monkeypatch.setattr(recovery_utils, "_last_report", {})
    assert chat("Final sample", "none", stream, [prohibited, ("6 kWh", None, "stop")]) == ("6 kWh", "stop", [])
    assert not caplog.records
    assert chat("Retry sample", "none", stream, [prohibited, prohibited]) == ("", "content_filter", [])
    assert len(caplog.records) == 1 and "tool" in caplog.text.lower()
    assert chat("Later sample", "none", stream, [("7 kWh", None, "stop")]) == ("7 kWh", "stop", [])


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("timeout", [False, True])
def test_failed_redraw_keeps_prose_but_no_rejected_call(chat, stream, timeout, caplog):
    caplog.set_level(logging.ERROR)
    first = ("The reading is 4 kWh.", "update", "tool_calls")
    second = TimeoutError("synthetic private detail") if timeout else ("", "update", "tool_calls")
    assert chat("Read meter", _TOOLS[0], stream, [first, second]) == (first[0], "stop", [])
    assert "redraw" in caplog.text and "synthetic private detail" not in caplog.text
    good = ('{"name":"read","arguments":{}}', None, "stop")
    assert chat("Read again", _TOOLS[0], stream, [good]) == ("", "tool_calls", ["read"])


@pytest.mark.parametrize("compact", [False, True])
def test_non_object_summary_response_keeps_prior_data_and_retries(memory_example, tmp_path, monkeypatch, compact):
    monkeypatch.setattr(state, "USERS", ["_example_tabletop_game_master_with_file_memory"])
    monkeypatch.setattr(recovery_utils, "_last_report", {})
    monkeypatch.setattr(compactor, "_compactor_locks", {})
    original = llm_api.get_endpoint_config

    def endpoint(name):
        config = original(name)
        if name == "Memory-Generation-Endpoint":
            return dict(config, apiTypeConfigFileName="OllamaApiGenerate")
        return config

    monkeypatch.setattr(llm_api, "get_endpoint_config", endpoint)
    monkeypatch.setattr(llm_service, "get_endpoint_config", endpoint)
    settings = dict(endpointName="Memory-Generation-Endpoint", preset="Memory-Generation-Endpoint")
    if compact:
        path = Path(config_utils.get_discussion_context_compactor_old_file_path("book"))
        settings.update(lookbackStartTurn=0, recentContextTokens=3, oldContextTokens=500)
        monkeypatch.setattr(compactor.ContextCompactorHandler, "_load_settings", lambda self: settings)
        node = dict(type="ContextCompactor")
    else:
        path = Path(config_utils.get_discussion_chat_summary_file_path("book"))
        memory = config_utils.get_discussion_memory_file_path("book")
        file_utils.write_chunks_with_hashes([("First", "prior"), ("Pending", "next")], memory)
        node = dict(type="chatSummarySummarizer", minMemoriesPerSummary=1,
                    prompt="[CHAT_SUMMARY] [LATEST_MEMORIES]", **settings)
    path.write_text(json.dumps([dict(text_block="Accepted", hash="prior")]))
    before = path.read_bytes()
    workflow = tmp_path / "summary.json"
    workflow.write_text(json.dumps([node, dict(type="Standard", endpointName="Responder-Endpoint",
                                               preset="Responder-Endpoint", prompt="Use {agent1Output}")]))
    attempts = []

    def post(handler, url, payload, **kwargs):
        if url.endswith("/api/generate"):
            assert ("archived event" if compact else "Pending") in payload["prompt"]
            attempts.append(payload)
            return [] if len(attempts) < 3 else {"response": "Recovered"}
        assert ("Accepted" if len(attempts) < 3 else "Recovered") in payload["messages"][-1]["content"]
        return {"choices": [{"message": {"content": "Reply"}, "finish_reason": "stop"}]}

    monkeypatch.setattr(BaseApiTransport, "execute_non_streaming_post", post)
    for count in (4, 5, 6):
        manager = WorkflowManager("summary", path_finder_func=lambda name: workflow)
        messages = [dict(role="user", content=f"archived event {i}") for i in range(count)]
        assert manager.run_workflow(messages, "turn", discussionId="book") == "Reply"
        assert len(attempts) == count - 3
        if count < 6:
            assert path.read_bytes() == before
    assert file_utils.read_chunks_with_hashes(str(path))[0][0] == "Recovered"


@pytest.mark.parametrize("stream", [False, True])
def test_filtered_proposals_use_visible_text(chat, stream, monkeypatch, caplog):
    from Middleware.workflows.processors import workflows_processor

    original = workflows_processor.get_endpoint_config

    def endpoint(name):
        return dict(original(name), removeThinking=True, startThinkTag="<think>", endThinkTag="</think>")

    monkeypatch.setattr(workflows_processor, "get_endpoint_config", endpoint)
    caplog.set_level(logging.ERROR)
    thought = "<think>Checking</think>"
    first = (thought + "Meter reads 6.", "update", "tool_calls")
    hidden = (thought, "update", "tool_calls")
    assert chat("Meter?", "none", stream, [first]) == ("Meter reads 6.", "stop", [])
    assert chat("Limit?", "none", stream, [(thought, "read", "length")]) == ("", "length", [])
    assert not caplog.records
    assert chat("Reading?", "none", stream, [hidden]) == ("", "content_filter", [])
    assert len(caplog.records) == 1 and "Checking" not in caplog.text
    assert chat("Sample?", _TOOLS[0], stream, [first, hidden]) == ("Meter reads 6.", "stop", [])
    assert chat("Again?", "none", stream, [(thought + thought, "update", "tool_calls")]) == (thought, "stop", [])
    assert chat("Next?", "none", stream, [("Ready", None, "stop")]) == ("Ready", "stop", [])

    def backup(name):
        config = original(name)
        return config if name == "General-Reasoning-Endpoint" else dict(
            config, backupEndpointName="General-Reasoning-Endpoint")

    monkeypatch.setattr(llm_api, "get_endpoint_config", backup)
    caplog.clear()
    assert chat("Backup?", "none", stream, [hidden, first]) == ("Meter reads 6.", "stop", [])
    assert not caplog.records


@pytest.mark.parametrize("stream", [False, True])
def test_filtered_proposals_ignore_only_configured_prefixes(chat, stream, monkeypatch, caplog):
    from Middleware.workflows.processors import workflows_processor as processor

    original = processor.get_endpoint_config
    section = processor.WorkflowProcessor._process_section

    def endpoint(name):
        return dict(original(name), removeThinking=True, startThinkTag="<think>", endThinkTag="</think>",
                    removeCustomTextFromResponseStartEndpointWide=True, responseStartTextToRemoveEndpointWide=["<final>"])

    def process(self, config, **kwargs):
        config.update(removeCustomTextFromResponseStart=True, responseStartTextToRemove="<answer>")
        return section(self, config, **kwargs)

    def reply(text):
        return (list(text) if stream else text, "update", "tool_calls")

    monkeypatch.setattr(processor, "get_endpoint_config", endpoint)
    monkeypatch.setattr(processor.WorkflowProcessor, "_process_section", process)
    caplog.set_level(logging.ERROR)
    prefix = "<think>Checking</think><answer><final>"
    first = reply(prefix + "Meter reads 6.")
    hidden = reply(prefix)
    assert chat("Read", "none", stream, [first]) == ("Meter reads 6.", "stop", [])
    assert chat("Again", "none", stream, [reply("<final><final>")]) == ("<final>", "stop", [])
    assert not caplog.records
    assert chat("Units", "none", stream, [hidden]) == ("", "content_filter", [])
    assert len(caplog.records) == 1 and "Checking" not in caplog.text
    assert chat("Value", _TOOLS[0], stream, [first, hidden]) == ("Meter reads 6.", "stop", [])
