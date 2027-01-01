"""Check file memory recovery through chat routes and competing recap updates."""

import json
import logging
from pathlib import Path
from unittest.mock import mock_open

import pytest

from Middleware.common import instance_global_variables as state
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.services.locking_service import LockingService
from Middleware.utilities import config_utils, file_utils, recovery_utils
from Middleware.workflows.handlers.impl import memory_node_handler
from Middleware.workflows.managers import workflow_manager
from Middleware.workflows.models.execution_context import ExecutionContext


@pytest.mark.parametrize("node, path_getter", [
    ("GetCurrentMemoryFromFile", config_utils.get_discussion_memory_file_path),
    ("GetCurrentSummaryFromFile", config_utils.get_discussion_chat_summary_file_path),
    ("GetCurrentStateDocument", config_utils.get_discussion_state_document_file_path),
    ("chatSummarySummarizer", config_utils.get_discussion_chat_summary_file_path),
])
@pytest.mark.parametrize("stream", [False, True])
def test_unavailable_file_allows_an_independent_answer_and_recovers(
        client, memory_example, mocker, caplog, node, path_getter, stream):
    mocker.patch.object(state, "USERS", ["chat-ui"])
    mocker.patch.object(recovery_utils, "_last_report", {})
    mocker.patch.object(LockingService, "__init__", return_value=None)
    mocker.patch.object(LockingService, "delete_node_locks")
    target = Path(path_getter("existing"))
    prior = "Prior" if node == "GetCurrentStateDocument" else '[{"text_block":"Prior","hash":"h0"}]'
    target.write_text(prior)
    real_stat = Path.stat

    def stat(path, *, follow_symlinks=True):
        if unavailable and path == target and follow_symlinks:
            raise FileNotFoundError("private marker")
        return real_stat(path, follow_symlinks=follow_symlinks)

    mocker.patch.object(Path, "stat", stat)
    write = mocker.spy(file_utils, "_atomic_write_bytes")
    caplog.set_level(logging.ERROR)
    history = [{"role": "system", "content": "[DiscussionId]existing[/DiscussionId]"}]
    for unavailable, direct, question in [(True, True, "Read"), (True, False, "Continue"),
                                          (False, False, "Resume"), (False, True, "Read again")]:
        nodes = [{"type": node}]
        if not direct:
            nodes.append({"type": "StaticResponse", "content": "Answer{agent1Output}"})
        mocker.patch.object(workflow_manager, "open", mock_open(read_data=json.dumps(nodes)), create=True)
        history.append({"role": "user", "content": question})
        response = client.post("/v1/chat/completions", json={"messages": history, "stream": stream, "model": "general"})
        assert response.status_code == 200
        expected = ("" if direct else "Answer") + ("" if unavailable else "Prior")
        if stream:
            lines = [line for line in response.get_data(as_text=True).splitlines() if line and line != ":"]
            assert lines[-1] == "data: [DONE]"
            choices = [json.loads(line.removeprefix("data: "))["choices"][0] for line in lines[:-1]]
            assert [choice["finish_reason"] for choice in choices if choice["finish_reason"]] == ["stop"]
            assert "".join(choice["delta"].get("content", "") for choice in choices) == expected
        else:
            assert response.json["choices"][0]["message"]["content"] == expected
        response.close()
        if unavailable:
            write.assert_not_called()
    assert target.read_text() == prior
    assert len(caplog.records) == 1
    assert "private marker" not in caplog.text and str(target) not in caplog.text


@pytest.mark.parametrize("prompt", ["[CHAT_SUMMARY] [LATEST_MEMORIES]", "Update"])
def test_parallel_recap_preserves_winner_and_leaves_new_chunks_pending(memory_example, mocker, prompt):
    mocker.patch.object(state, "USERS", ["chat-ui"])
    memory = config_utils.get_discussion_memory_file_path("existing")
    summary = config_utils.get_discussion_chat_summary_file_path("existing")
    Path(memory).write_text('[{"text_block":"zero","hash":"h0"},{"text_block":"one","hash":"h1"}]')
    Path(summary).write_text('[{"text_block":"zero","hash":"h0"}]')
    context = ExecutionContext("request", "workflow", "existing", {
        "type": "chatSummarySummarizer", "prompt": prompt, "minMemoriesPerSummary": 1,
    }, [{"role": "user", "content": "Continue"}], False)

    def recap():
        return memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None).handle(context)

    prompts = []

    def generate(context):
        prompts.append(context.config["prompt"])
        if len(prompts) == 1:
            file_utils.update_chunks_with_hashes([("two", "h2")], memory)
            assert recap() == "zero one two"
            return "stale"
        if len(prompts) == 2:
            return "zero one two"
        file_utils.update_chunks_with_hashes([("four", "h4")], memory)
        return "zero one two three"

    dispatch = mocker.patch.object(LLMDispatchService, "dispatch", side_effect=generate)
    assert recap() == "zero one two"
    assert file_utils.read_chunks_with_hashes(summary) == [("zero one two", "h2")]
    file_utils.update_chunks_with_hashes([("three", "h3")], memory)
    assert recap() == "zero one two three"
    assert file_utils.read_chunks_with_hashes(summary) == [("zero one two three", "h3")]
    if prompt != "Update":
        assert prompts == ["zero one", "zero one\n------------\ntwo", "zero one two three"]
    dispatch.side_effect = ["all five"]
    assert recap() == "all five"
    assert recap() == "all five"
    assert dispatch.call_count == 4
    assert file_utils.read_chunks_with_hashes(summary) == [("all five", "h4")]


def test_missing_files_preserve_reader_results_without_an_error(memory_example, mocker, caplog):
    mocker.patch.object(state, "USERS", ["chat-ui"])
    mocker.patch.object(recovery_utils, "_last_report", {})
    caplog.set_level(logging.ERROR)
    handler = memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None)
    for node, expected in [
        ("GetCurrentSummaryFromFile", "There is not yet a summary file"),
        ("GetCurrentMemoryFromFile", "There are not yet any memories"),
        ("GetCurrentStateDocument", "No state document has been created yet"),
        ("chatSummarySummarizer", "There is not yet a summary file"),
    ]:
        context = ExecutionContext("request", "workflow", "new", {"type": node}, [], False)
        assert handler.handle(context) == expected
    assert not caplog.records
