"""Discussion routing and rolling summary progress with in-memory storage."""

import json
import logging
from unittest.mock import mock_open

import pytest

from Middleware.models.generated_text import CappedText
from Middleware.services import memory_service
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.services.locking_service import LockingService
from Middleware.utilities import recovery_utils
from Middleware.workflows.handlers.impl import context_compactor_handler, memory_node_handler
from Middleware.workflows.managers import workflow_manager
from Middleware.workflows.models.execution_context import ExecutionContext


@pytest.mark.parametrize("explicit, tag", [(None, ""), (None, "  "), ("", "other"), ("  ", "other")])
def test_blank_discussion_skips_compactor_and_cursor_storage(mocker, explicit, tag):
    nodes = [
        {"type": "ContextCompactor"},
        {"type": "ConversationChunkProcessor", "id": "notes", "workflowName": "child", "cursorDirectory": "data"},
        {"type": "StaticResponse", "content": "Answer"},
    ]
    mocker.patch.object(LockingService, "__init__", return_value=None)
    mocker.patch.object(LockingService, "delete_node_locks")
    mocker.patch.object(workflow_manager, "WorkflowVariableManager")
    mocker.patch("Middleware.workflows.processors.workflows_processor.get_chat_template_name", return_value="")
    mocker.patch.object(workflow_manager, "open", mock_open(read_data=json.dumps(nodes)), create=True)
    manager = workflow_manager.WorkflowManager("custom", path_finder_func=lambda name: name)
    manager.workflow_variable_service.apply_variables.side_effect = lambda text, context: text
    compactor = manager.node_handlers["ContextCompactor"]
    mocker.patch.object(compactor, "_load_settings", return_value={})
    load_state = mocker.patch.object(compactor, "_load_state", return_value=[])
    chunks = manager.node_handlers["ConversationChunkProcessor"]
    cursor = mocker.patch.object(chunks, "_resolve_chunk_cursor_path")
    mocker.patch.object(chunks, "_load_chunk_cursor", return_value=[])

    messages = [{"role": "user", "content": f"[DiscussionId]{tag}[/DiscussionId]Continue"}]
    assert manager.run_workflow(messages, "request", discussionId=explicit) == "Answer"
    assert messages[0]["content"] == "Continue"
    load_state.assert_not_called()
    cursor.assert_not_called()


@pytest.mark.parametrize("prompt, count, blank", [
    ("[CHAT_SUMMARY] [LATEST_MEMORIES]", 1, ""),
    ("Update the summary", 1, "  "),
    ("Update the summary", 1, CappedText("partial")),
    ("[CHAT_SUMMARY] [LATEST_MEMORIES]", 3, CappedText("partial")),
    ("[CHAT_SUMMARY] [LATEST_MEMORIES]", 3, "\n"),
])
def test_blank_summary_preserves_bookmark_and_retries_pending_work(mocker, caplog, prompt, count, blank):
    mocker.patch.object(recovery_utils, "_last_report", {})
    caplog.set_level(logging.ERROR)
    stored = {
        "memories": [(f"note{i}", f"h{i}") for i in range(count + 1)],
        "summary": [("accepted", "h0")],
    }
    for module in (memory_service, memory_node_handler):
        mocker.patch.object(module, "get_discussion_memory_file_path", return_value="memories")
        mocker.patch.object(module, "get_discussion_chat_summary_file_path", return_value="summary")
        mocker.patch.object(module, "read_chunks_with_hashes", side_effect=lambda path, **kw: stored[path])

    def save(chunks, path, mode, **kwargs):
        assert mode == "overwrite" and path == "summary"
        stored[path] = chunks

    writes = mocker.patch.object(memory_node_handler, "update_chunks_with_hashes", side_effect=save)
    handler = memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None)
    context = ExecutionContext("request", "workflow", "discussion", {
        "type": "chatSummarySummarizer", "prompt": prompt,
        "minMemoriesPerSummary": 1, "loopIfMemoriesExceed": 1,
    }, [], False)
    first = 1 if count > 1 else 0
    accepted = "updated" if first else "accepted"
    dispatch = mocker.patch.object(LLMDispatchService, "dispatch", side_effect=["updated"] * first + [blank, blank])

    for turn in ("Start", "Continue"):
        context.messages.append({"role": "user", "content": turn})
        assert handler.handle(context) == accepted
        assert stored["summary"] == [(accepted, f"h{first}")]
        assert writes.call_count == first

    assert len(caplog.records) == 1 and "Chat summary" in caplog.text
    assert "partial" not in caplog.text
    caplog.clear()
    mocker.patch.object(recovery_utils, "_last_report", {})
    dispatch.side_effect = [f"summary{i}" for i in range(first + 1, count + 1)]
    assert handler.handle(context) == f"summary{count}"
    assert stored["summary"] == [(f"summary{count}", f"h{count}")]
    assert writes.call_count == count
    assert handler.handle(context) == f"summary{count}"
    assert not caplog.records
    if count > 1:
        prompts = [call.kwargs["context"].config["prompt"] for call in dispatch.call_args_list]
        assert prompts == ["accepted note1", "updated note2", "updated note2", "updated note2", "summary2 note3"]


def test_dangling_memory_link_cannot_be_replaced_by_empty_state(mocker):
    from pathlib import Path
    from Middleware.utilities import file_utils

    probe = mocker.patch.object(Path, "stat", side_effect=[FileNotFoundError, object()])
    mocker.patch.object(Path, "mkdir")
    write = mocker.patch.object(file_utils, "_atomic_write_bytes")
    with pytest.raises(OSError):
        file_utils.read_chunks_with_hashes("memories.json")
    assert probe.call_args.kwargs == {"follow_symlinks": False}
    write.assert_not_called()

    probe.side_effect = None
    mocker.patch.object(file_utils, "_read_json_file", return_value=[{"text_block": "prior", "hash": "h1"}])
    assert file_utils.read_chunks_with_hashes("memories.json") == [("prior", "h1")]


@pytest.mark.parametrize("node_type, method, healthy, unavailable", [
    ("chatSummarySummarizer", "get_latest_memory_chunks_with_hashes_since_last_summary", [], "prior"),
    ("chatSummarySummarizer", "get_summary_chunks", [("prior", "h1")], ""),
    ("GetCurrentStateDocument", "get_current_state_document", "prior", ""),
    ("GetCurrentSummaryFromFile", "get_current_summary", "prior", ""),
    ("GetCurrentMemoryFromFile", "get_current_memories", ["prior"], ""),
])
def test_unavailable_memory_does_not_prevent_a_reply(mocker, node_type, method, healthy, unavailable):
    handler = memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None)
    context = ExecutionContext("request", "workflow", "discussion", {"type": node_type}, [], False)
    pending_method = "get_latest_memory_chunks_with_hashes_since_last_summary"
    if method != pending_method:
        mocker.patch.object(handler.memory_service, pending_method, return_value=[])
    if method != "get_summary_chunks":
        mocker.patch.object(handler.memory_service, "get_summary_chunks", return_value=[("prior", "h1")])
    mocker.patch.object(handler.memory_service, method, side_effect=[PermissionError, PermissionError, healthy])
    for turn in ("Start", "Continue", "Resume"):
        context.messages.append({"role": "user", "content": turn})
        assert handler.handle(context) == ("prior" if turn == "Resume" else unavailable)


@pytest.mark.parametrize("prompt", ["[LATEST_MEMORIES]", "Summarize notes"])
def test_failed_summary_save_keeps_previous_bookmark_until_retry(mocker, prompt):
    handler = memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None)
    context = ExecutionContext("request", "workflow", "discussion", {
        "type": "chatSummarySummarizer", "prompt": prompt, "minMemoriesPerSummary": 1,
    }, [], False)
    pending = [("new fact", "h2")]
    mocker.patch.object(handler.memory_service, "get_latest_memory_chunks_with_hashes_since_last_summary",
                        return_value=pending)
    mocker.patch.object(handler.memory_service, "get_summary_chunks", return_value=[("prior", "h1")])
    mocker.patch.object(memory_node_handler, "get_discussion_memory_file_path", return_value="memories")
    mocker.patch.object(memory_node_handler, "get_discussion_chat_summary_file_path", return_value="summary")
    mocker.patch.object(memory_node_handler, "read_chunks_with_hashes", return_value=[("prior", "h1")])
    save = mocker.patch.object(memory_node_handler, "update_chunks_with_hashes", side_effect=[OSError, None])
    mocker.patch.object(LLMDispatchService, "dispatch", side_effect=["unsaved", "recovered"])
    assert handler.handle(context) == "prior"
    assert handler.handle(context) == "recovered"
    assert save.call_args.args[0] == [("recovered", "h2")]


def test_rejected_oldest_summary_reports_degradation_then_retries(mocker, caplog):
    mocker.patch.object(recovery_utils, "_last_report", {})
    caplog.set_level(logging.ERROR)
    handler = context_compactor_handler.ContextCompactorHandler(None, None)
    messages = [{"role": "user", "content": value} for value in ("First", "Second", "Older", "Recent")]
    context = ExecutionContext("request", "workflow", "discussion", {}, messages, False)
    mocker.patch.object(handler, "_load_settings", return_value={})
    mocker.patch.object(handler, "_calculate_boundaries", return_value={"old_start_idx": 2, "recent_start_idx": 3})
    stored = {"old": [], "oldest": []}
    mocker.patch.object(handler, "_load_state", side_effect=lambda _, section, **kw: stored[section])
    save = mocker.patch.object(handler, "_save_state", side_effect=lambda _, section, chunks, **kw:
                               stored.update({section: chunks}))
    generate = mocker.patch.object(handler, "_call_llm", side_effect=[
        "Earlier notes", "Project status", "First\nSecond",
        "Earlier notes", "Project status", "First\nSecond",
        "Earlier notes", "Project status", "Initial status",
    ])
    for _ in range(2):
        assert handler.handle(context) == ""
        save.assert_not_called()
    assert len(caplog.records) == 1 and "Context compaction" in caplog.text
    assert "First" not in caplog.text and "Second" not in caplog.text
    caplog.clear()
    mocker.patch.object(recovery_utils, "_last_report", {})
    for _ in range(2):
        output = handler.handle(context)
        assert "Earlier notes" in output and "Initial status" in output
    assert generate.call_count == 9 and save.call_count == 2
    assert not caplog.records


def test_intervening_summary_cannot_split_prompt_from_bookmark(mocker):
    stored = {"summary": [("zero", "h0")], "memories": [("zero", "h0"), ("one", "h1"), ("two", "h2")]}

    def read(path, **kwargs):
        if path == "memories":
            stored["summary"] = [("zero one", "h1")]
        return stored[path]

    for module in (memory_service, memory_node_handler):
        mocker.patch.object(module, "get_discussion_memory_file_path", return_value="memories")
        mocker.patch.object(module, "get_discussion_chat_summary_file_path", return_value="summary")
        mocker.patch.object(module, "read_chunks_with_hashes", side_effect=read)
    save = mocker.patch.object(memory_node_handler, "update_chunks_with_hashes")
    dispatch = mocker.patch.object(LLMDispatchService, "dispatch", side_effect=["stale", "complete"])
    handler = memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None)
    context = ExecutionContext("request", "workflow", "discussion", {
        "type": "chatSummarySummarizer", "prompt": "[CHAT_SUMMARY]: [LATEST_MEMORIES]", "minMemoriesPerSummary": 1,
    }, [], False)
    assert handler.handle(context) == "zero one"
    assert dispatch.call_args.kwargs["context"].config["prompt"] == "zero: one\n------------\ntwo"
    save.assert_not_called()
    assert handler.handle(context) == "complete"
    assert dispatch.call_args.kwargs["context"].config["prompt"] == "zero one: two"
    assert save.call_args.args[0] == [("complete", "h2")]
