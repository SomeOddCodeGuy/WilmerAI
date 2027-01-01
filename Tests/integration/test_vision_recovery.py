"""Exercise independent text replies and caption replacement across discussion turns."""

import hashlib
import json
import logging
from pathlib import Path

import pytest

from Middleware.common import instance_global_variables as state
from Middleware.exceptions.invalid_llm_response_error import InvalidLlmResponseError
from Middleware.llmapis import llm_api
from Middleware.llmapis.handlers.base.base_api_transport import BaseApiTransport
from Middleware.utilities import config_utils, recovery_utils
from Middleware.workflows.handlers.impl import specialized_node_handler as nodes
from Middleware.workflows.models.execution_context import ExecutionContext


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("backup", [False, True])
def test_general_recovers_replaced_captions(memory_example, client, monkeypatch, mocker, caplog, stream, backup):
    """Keep a valid source during a failed replacement, then retry and restore the new group."""
    monkeypatch.setattr(state, "USERS", ["chat-ui-discussionid"])
    monkeypatch.setattr(recovery_utils, "_last_report", {})
    mocker.patch("requests.Session")
    caplog.set_level(logging.ERROR)
    original = llm_api.get_endpoint_config

    def endpoint(name):
        if name == "second-vision":
            return original("Vision-Endpoint")
        config = original(name)
        if name == "Vision-Endpoint" and backup:
            return dict(config, backupEndpointName="second-vision")
        return config

    monkeypatch.setattr(llm_api, "get_endpoint_config", endpoint)
    cache = Path(config_utils.get_discussion_vision_responses_file_path("charts"))
    attempts, prompts = [], []
    captions = {"YQ==": "Axis caption", "Yg==": "Blue caption", "Yw==": "Legend caption"}

    def post(handler, url, payload, *args, **kwargs):
        response = mocker.MagicMock()
        if url.endswith("/api/v1/generate"):
            image, = payload["images"]
            attempts.append(image)
            if image not in captions:
                raise TimeoutError("private vision detail")
            response.json.return_value = {"results": [{"text": captions[image]}]}
        else:
            prompts.append(payload["messages"][-1]["content"])
            message = {"content": "Answer"}
            if stream:
                response.__enter__.return_value.iter_lines.return_value = [
                    "data: " + json.dumps({"choices": [{"delta": delta, "finish_reason": reason}]})
                    for delta, reason in [({"role": "assistant"}, None), (message, None), ({}, "stop")]]
            else:
                response.json.return_value = {"choices": [{"message": message, "finish_reason": "stop"}]}
        return response

    monkeypatch.setattr(BaseApiTransport, "_post_with_retries", post)

    def source(text, *images):
        parts = [{"type": "text", "text": text}]
        for image in images:
            parts.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + image}})
        return {"role": "user", "content": parts}

    def send(question, *images):
        messages = [
            {"role": "system", "content": "[DiscussionId]charts[/DiscussionId]"},
            source("Axes", "YQ=="), source("Plot", *images), source(question),
        ]
        response = client.post("/v1/chat/completions", json=dict(messages=messages, stream=stream, model="general"))
        assert response.status_code == 200
        if stream:
            lines = [line for line in response.get_data(as_text=True).splitlines() if line]
            assert lines[-1] == "data: [DONE]"
            events = [json.loads(line.removeprefix("data: "))["choices"][0] for line in lines[:-1]]
            assert [event["finish_reason"] for event in events if event["finish_reason"]] == ["stop"]
            assert "".join(event["delta"].get("content") or "" for event in events) == "Answer"
        else:
            choice = response.json["choices"][0]
            assert choice["message"]["content"] == "Answer" and choice["finish_reason"] == "stop"
        prompt, = prompts
        prompts.clear()
        assert question in prompt and "Axis caption" in prompt
        assert "private vision detail" not in prompt and "Vision captions" not in prompt
        if question != "Initial":
            assert "Blue caption" not in prompt
        return prompt

    assert "Blue caption" in send("Initial", "Yg==")
    assert attempts == ["YQ==", "Yg=="]
    assert not caplog.records
    for question in ("Edited", "Another question"):
        assert "Legend caption" in send(question, "Yw==", "ZA==")
        assert "Legend caption" not in cache.read_text()
    assert attempts[2:] == (["Yw=="] + ["ZA=="] * (2 if backup else 1)) * 2
    assert caplog.text.count("Vision captions:") == 1
    assert "private vision detail" not in caplog.text and "ZA==" not in caplog.text
    assert "Legend caption" not in send("No attachments on plot")
    captions["ZA=="] = "Red caption"
    assert "Red caption" in send("Retry", "Yw==", "ZA==")
    assert attempts[-2:] == ["Yw==", "ZA=="]
    saved = cache.read_bytes()
    assert b"Red caption" in saved and b"Legend caption" in saved
    attempts.clear()
    restored = send("Later")
    assert "Red caption" in restored and "Legend caption" in restored
    assert not attempts and cache.read_bytes() == saved


def test_required_caption_failure_retires_prior_link(memory_example, mocker):
    """Read a flat cache, fail a required replacement, then recover from current inputs."""
    cache = Path(config_utils.get_discussion_vision_responses_file_path("charts"))
    cache.parent.mkdir(parents=True)
    old_key = hashlib.sha256(b"userChartblue").hexdigest()
    cache.write_text(json.dumps({old_key: "Blue"}))
    dispatch = mocker.patch.object(nodes.LLMDispatchService, "dispatch",
                                   side_effect=[InvalidLlmResponseError("invalid response"), "Red"])

    def run(*images):
        context = ExecutionContext(
            request_id="turn", workflow_id="charts", discussion_id="charts", stream=False,
            messages=[dict(role="user", content="Chart", images=list(images))],
            config=dict(type="ImageProcessor", saveVisionResponsesToDiscussionId=True))
        handler = nodes.SpecializedNodeHandler(workflow_manager=mocker.Mock(), workflow_variable_service=mocker.Mock())
        return handler.handle(context)

    assert run("blue") == "Blue"
    dispatch.assert_not_called()
    with pytest.raises(InvalidLlmResponseError):
        run("red")
    assert "Blue" not in run()
    assert json.loads(cache.read_text())[old_key] == "Blue"
    assert run("red") == run() == "Red"
    assert dispatch.call_count == 2


@pytest.mark.parametrize("policy", ["required", "optional"])
@pytest.mark.parametrize("replace_plot", [True, False])
def test_late_failure_preserves_intervening_captions(memory_example, mocker, policy, replace_plot):
    """A failed replacement may retire only its still-current association."""
    def run(request, plot=None, legend=None):
        messages = [dict(role="user", content=label, images=[image] if image else [])
                    for label, image in (("Plot", plot), ("Legend", legend))]
        context = ExecutionContext(
            request_id=request, workflow_id="charts", discussion_id="charts", stream=False, messages=messages,
            config=dict(type="ImageProcessor", saveVisionResponsesToDiscussionId=True, maintenanceFailurePolicy=policy))
        handler = nodes.SpecializedNodeHandler(workflow_manager=mocker.Mock(), workflow_variable_service=mocker.Mock())
        return handler.handle(context).split("\n-------------\n")

    def dispatch(context, explicit_images, **kwargs):
        if context.request_id == "slow":
            run("fast", "r" if replace_plot else None, "g")
            assert run("read") == ["Red" if replace_plot else "Blue", "Green"]
            raise TimeoutError()
        return {"b": "Blue", "y": "Yellow", "r": "Red", "g": "Green"}[explicit_images[0]]

    mocker.patch.object(nodes.LLMDispatchService, "dispatch", side_effect=dispatch)
    assert run("initial", "b", "y") == ["Blue", "Yellow"]
    if policy == "required":
        with pytest.raises(TimeoutError):
            run("slow", "r")
    else:
        run("slow", "r")
    assert run("final") == (["Red", "Green"] if replace_plot else ["Green"])
