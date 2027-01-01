"""Check tool failure results through workflow dispatch and chat response formatting."""

import io
import json
import logging
import subprocess
from types import SimpleNamespace

import pytest

from Middleware.api import api_helpers
from Middleware.utilities import recovery_utils, streaming_utils
from Middleware.workflows.handlers.impl import specialized_node_handler, web_fetch_handler
from Middleware.workflows.handlers.impl.curl_command_handler import CurlCommandHandler
from Middleware.workflows.handlers.impl.mcp_tool_call_handler import MCPToolCallHandler
from Middleware.workflows.handlers.impl.sub_workflow_handler import SubWorkflowHandler
from Middleware.workflows.processors import workflows_processor
from Middleware.workflows.streaming import response_handler
from Middleware.workflows.tools import mcp_client_tool

MCP_NODE = {"type": "MCPToolCall", "server": "registry-entry", "tool": "lookup", "onError": "return"}


@pytest.fixture
def reply(mocker):
    mocker.patch.object(recovery_utils, "_last_report", {})
    mocker.patch.object(workflows_processor, "LockingService")
    mocker.patch.object(workflows_processor, "TimestampService")
    mocker.patch.object(workflows_processor, "get_chat_template_name", return_value="chat")
    mocker.patch.object(specialized_node_handler, "LockingService")
    mocker.patch.object(response_handler, "get_is_chat_complete_add_user_assistant", return_value=False)
    mocker.patch.object(api_helpers.instance_global_variables, "get_api_type", return_value="openaichatcompletion")
    mocker.patch.object(api_helpers, "get_model_name", return_value="example")
    mocker.patch.object(streaming_utils.time, "sleep")

    def child(workflow_name, messages, is_streaming, non_responder, **kwargs):
        workflows = {"lookup": [MCP_NODE], "fallback": [{"type": "StaticResponse", "content": "check the report"}]}
        return execute(workflows[workflow_name], messages, is_streaming, non_responder)

    variables = SimpleNamespace(apply_variables=lambda text, context: text.format(**context.agent_outputs))
    services = dict(workflow_manager=SimpleNamespace(run_custom_workflow=child), workflow_variable_service=variables)
    nested = SubWorkflowHandler(**services)
    handlers = {
        "CustomWorkflow": nested,
        "ConditionalCustomWorkflow": nested,
        "MCPToolCall": MCPToolCallHandler(**services),
        "CurlCommand": CurlCommandHandler(**services),
        "WebFetch": web_fetch_handler.WebFetchHandler(**services),
        "StaticResponse": specialized_node_handler.SpecializedNodeHandler(**services),
    }

    def execute(nodes, messages, stream, internal=None):
        processor = workflows_processor.WorkflowProcessor(
            node_handlers=handlers, llm_handler_service=None, workflow_variable_service=variables,
            workflow_config_name="example", workflow_file_config={}, configs=nodes, request_id="request",
            workflow_id="workflow", discussion_id="discussion", messages=messages, stream=stream,
            non_responder_flag=internal, first_node_system_prompt_override=None, first_node_prompt_override=None,
        )
        if stream:
            return processor.execute()
        result, = processor.execute()
        return result

    def chat(nodes, stream, message="status"):
        output = execute(nodes, [{"role": "user", "content": message}], stream)
        if not stream:
            response = api_helpers.response_builder.build_openai_chat_completion_response(output)
            return response["choices"][0]["message"]["content"]
        *frames, end = output
        assert end == "data: [DONE]\n\n"
        choices = [json.loads(frame.removeprefix("data: "))["choices"][0] for frame in frames]
        assert choices[-1]["finish_reason"] == "stop"
        return "".join(choice["delta"].get("content", "") for choice in choices)

    return chat


@pytest.mark.parametrize("stream", [False, True])
def test_mcp_errors_stay_in_workflow_and_next_call_succeeds(reply, stream, mocker, caplog):
    caplog.set_level(logging.ERROR)
    registry = mocker.patch.object(mcp_client_tool, "load_mcp_server_config", side_effect=[
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "decoder detail"),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "decoder detail"),
    ])
    nested = {"type": "CustomWorkflow", "workflowName": "lookup"}
    assert reply([MCP_NODE], stream) == ""
    assert reply([nested], stream, "check again") == ""
    assert registry.call_count == 2
    transport_error = mcp_client_tool.MCPToolCallError(
        "MCP call failed.", node_output="MCP call to 'registry-entry.lookup' failed: unavailable")
    calls = mocker.patch.object(mcp_client_tool.MCPClient, "call_tool",
                                side_effect=[transport_error, transport_error, "report ready"])
    assert reply([nested], stream, "new request") == ""
    fallback = {"type": "ConditionalCustomWorkflow", "conditionalKey": "{agent1Output}",
                "conditionalWorkflows": {transport_error.node_output: "fallback"},
                "UseDefaultContentInsteadOfWorkflow": "unexpected branch"}
    assert reply([nested, fallback], stream, "use alternate route") == "check the report"
    assert calls.call_count == 2
    assert reply([nested], stream, "next request") == "report ready"
    assert calls.call_count == 3
    assert "MCPToolCall" in caplog.text
    assert "registry-entry" not in caplog.text
    assert "decoder detail" not in caplog.text and "unavailable" not in caplog.text


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_explicit_responder_retains_internal_result_for_later_nodes(reply, stream, nested, mocker):
    error = mcp_client_tool.MCPToolCallError("No tool result.", node_output="lookup failed")
    mocker.patch.object(mcp_client_tool.MCPClient, "call_tool", side_effect=error)
    after = mocker.spy(specialized_node_handler.SpecializedNodeHandler, "handle_static_response")
    node = {"type": "CustomWorkflow", "workflowName": "lookup"} if nested else MCP_NODE
    responder = {**node, "is_responder": True, "useGroupChatTimestampLogic": True}
    assert reply([responder, {"type": "StaticResponse", "content": "{agent1Output}"}],
                 stream, "Status:") == ""
    after.assert_called_once()
    assert after.spy_return == "lookup failed"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("kind", ["CurlCommand", "WebFetch"])
def test_curl_cleanup_timeout_is_not_a_reply(reply, stream, kind, mocker):
    child = mocker.Mock(stdout=io.BytesIO(b"partial"), stderr=io.BytesIO(b"private"))
    child.wait.side_effect = subprocess.TimeoutExpired(["curl", "private"], 1)
    launch = mocker.patch.object(subprocess, "Popen", return_value=child)
    node = {"type": kind, "onError": "return", "outputFormat": "full"}
    if kind == "WebFetch":
        mocker.patch.object(web_fetch_handler.shutil, "which", return_value="curl")
        directory = mocker.patch.object(web_fetch_handler.tempfile, "TemporaryDirectory")
        directory.return_value.__enter__.return_value = "unused"
        node.update(transport="curl", url="https://example.invalid")
    else:
        node["args"] = ["example.invalid"]
    assert reply([node], stream) == ""
    launch.assert_called_once()
    child.kill.assert_called_once()


@pytest.mark.parametrize("stream", [False, True])
def test_web_fetch_timeout_after_headers_keeps_envelope_internal(reply, stream, mocker, caplog):
    node = dict(type="WebFetch", transport="curl", onError="return", outputFormat="full", url="https://example.invalid")
    mocker.patch.object(web_fetch_handler.shutil, "which", return_value="curl")
    directory = mocker.patch.object(web_fetch_handler.tempfile, "TemporaryDirectory")
    directory.return_value.__enter__.return_value = "unused"
    mocker.patch.object(web_fetch_handler, "open", create=True,
                        side_effect=lambda *args: io.BytesIO(b"HTTP/1.1 200 OK\r\n\r\n"))

    def child(*args, **kwargs):
        return mocker.Mock(stdout=io.BytesIO(b"partial"), stderr=io.BytesIO(b"private detail"), returncode=28)

    launch = mocker.patch.object(subprocess, "Popen", side_effect=child)
    error = json.dumps(dict(error="WebFetch curl request failed: private detail", status_code=200,
                            headers={}, body="partial"))
    branch = dict(type="ConditionalCustomWorkflow", conditionalKey="{agent1Output}",
                  conditionalWorkflows={error: "fallback"}, UseDefaultContentInsteadOfWorkflow="unexpected branch")
    caplog.set_level(logging.WARNING)
    assert reply([node], stream) == ""
    assert reply([node, branch], stream) == "check the report"
    assert reply([dict(node, outputFormat="text")], stream) == "partial"
    assert launch.call_count == 3
    assert any(record.levelno == logging.ERROR and "WebFetch" in record.message for record in caplog.records)
    assert "private detail" not in caplog.text
