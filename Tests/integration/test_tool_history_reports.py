"""Follow optional result reports through both chat routes and the authored XML prompt."""

import json
from xml.etree import ElementTree

import pytest

from Middleware.api import workflow_gateway
from Middleware.common import instance_global_variables
from Middleware.llmapis.handlers.base.base_api_transport import BaseApiTransport
from Middleware.models.conversation_message import bookmark_content
from Middleware.services.vision_caption_selection_service import VisionCaptionSelection
from Middleware.utilities import config_utils


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/api/chat"])
@pytest.mark.parametrize("stream", [False, True])
def test_tool_reports_survive_ingestion_and_grouping(memory_example, client, mocker, path, stream):
    mocker.patch.object(instance_global_variables, "USERS", ["chat-ui"])
    mocker.patch.object(config_utils, "get_liveness_tool_call", return_value={"toolName": "noop"})
    collapse = mocker.spy(workflow_gateway, "collapse_duplicate_tool_calls")
    mocker.patch("requests.Session")
    prompts = []

    def post(handler, url, payload, *args, **kwargs):
        prompts.append(payload["messages"][-1]["content"])
        message = {"content": "Answer"}
        response = mocker.MagicMock()
        if stream:
            response.__enter__.return_value.iter_lines.return_value = [
                "data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": reason}]})
                for delta, reason in [({"role": "assistant"}, None), (message, None), ({}, "stop")]]
        else:
            response.json.return_value = {"choices": [{"message": message, "finish_reason": "stop"}]}
        return response

    mocker.patch.object(BaseApiTransport, "_post_with_retries", post)
    messages = [
        {"role": "user", "content": "Check"},
        {"role": "assistant", "tool_calls": [{"function": {"name": "scan", "arguments": {}}}]},
        {"role": "tool", "tool_name": "scan", "content": "offline", "is_error": True},
        {"role": "assistant", "tool_calls": [{"id": "ready", "function": {"name": "ready", "arguments": {}}}]},
        {"role": "tool", "tool_call_id": "ready", "content": "yes"},
    ]
    for i in range(3):
        messages.extend([
            {"role": "assistant", "tool_calls": [{"id": str(i), "function": {"name": "read", "arguments": {}}}]},
            {"role": "tool", "tool_call_id": str(i), "tool_name": "read", "content": "same", "is_error": False},
        ])
    last_report = messages[-1]

    def send(name, failed):
        last_report.update(tool_name=name, is_error=failed)
        response = client.post(path, json={"model": "general", "messages": messages, "stream": stream})
        assert response.status_code == 200 and "Answer" in response.get_data(as_text=True)
        prompt, = prompts
        prompts.clear()
        records = ElementTree.fromstring(prompt.split("</tool_results>")[0] + "</tool_results>")
        first, second, repeated = records
        assert first.get("status") is None and first.get("tool") == "scan"
        assert first.find("output").attrib == {"is_error": "true"}
        assert second.find("output").attrib == {} and second.findtext("output") == "yes"
        assert repeated.findtext("output").startswith("same\n\n[Wilmer note:")
        history = collapse.spy_return
        assert dict(history[2]) == {"role": "tool", "content": "offline"}
        assert set(history[6]) == {"role", "content", "tool_call_id"}
        return history, repeated.find("output").attrib

    original, attrs = send("read", False)
    assert attrs == {}
    bookmark = bookmark_content(original[6])
    original[6]["images"] = ["image"]
    initial = VisionCaptionSelection(original, {})
    cache = {initial.image_keys[6]: "Chart"}
    initial.update_references(cache)
    messages.append({"role": "user", "content": "Follow up"})
    original[6].pop("images")
    assert VisionCaptionSelection(original, cache).restored == {6: "Chart"}
    mixed, attrs = send("read", True)
    assert attrs == {"is_error": "true", "status": "mixed_error_reports"}
    assert not VisionCaptionSelection(mixed, cache).restored
    conflict, attrs = send("other", False)
    assert attrs == {"mixed_tool_names": "true", "reported_tool": "other"}
    assert bookmark_content(conflict[6]) == bookmark
    assert not VisionCaptionSelection(conflict, cache).restored
