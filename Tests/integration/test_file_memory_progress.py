"""Exercise file memory updates from the last saved discussion bookmark."""

import hashlib
import json
from unittest.mock import patch

import pytest

from Middleware.models.generated_text import CappedText
from Middleware.utilities import recovery_utils
from Middleware.workflows.models.execution_context import ExecutionContext
from Middleware.workflows.tools import slow_but_quality_rag_tool as rag


@pytest.fixture
def mock_context(memory_example, mocker, tmp_path):
    mocker.patch.object(recovery_utils, "_last_report", {})
    mocker.patch.object(rag, "get_discussion_id_workflow_path", return_value=str(tmp_path / "workflow.json"))
    mocker.patch.object(rag, "get_discussion_memory_file_path", return_value=str(tmp_path / "memories.json"))
    return ExecutionContext("request", "workflow", "sample", {}, [], False)


@pytest.mark.parametrize("prior,first_result", [
    (False, ["first", " "]),
    (True, ["first", ""]),
    (True, ["first", CappedText("partial")]),
    (True, ["only one"]),
])
def test_incomplete_file_memories_retry_from_previous_bookmark(
        mocker, mock_context, tmp_path, prior, first_result):
    path = tmp_path / "memories.json"
    tracker = tmp_path / "condensation_tracker.json"
    tracker.write_text('{"lastCondensationHash": "previous"}')
    events = [{"role": "user", "content": f"event {i}"} for i in range(4)]
    mock_context.messages = events[:3]
    existing = []
    if prior:
        previous = {"role": "assistant", "content": "earlier event"}
        mock_context.messages.insert(0, previous)
        existing = [("earlier summary", hashlib.sha256(previous["content"].encode("utf-8")).hexdigest())]
        path.write_text(json.dumps([{"text_block": existing[0][0], "hash": existing[0][1]}]))
    before = path.read_bytes() if prior else None
    mocker.patch.object(rag, "load_config", return_value={
        "lookbackStartTurn": 1, "chunkEstimatedTokenSize": 1, "condenseMemories": True})
    mocker.patch.object(rag, "get_discussion_condensation_tracker_file_path", return_value=str(tracker))
    tool = rag.SlowButQualityRAGTool()
    generate = mocker.patch.object(tool, "_summarize_memory_chunks", return_value=first_result)
    condense = mocker.patch.object(tool, "_condense_memories_already_locked")

    tool.handle_discussion_id_flow(mock_context)
    generate.assert_called_once()
    assert rag.read_chunks_with_hashes(str(path)) == existing
    if prior:
        assert path.read_bytes() == before
    assert tracker.read_text() == '{"lastCondensationHash": "previous"}'
    condense.assert_not_called()

    mock_context.messages.append(events[3])
    generate.return_value = ["one", "two", "three"]
    tool.handle_discussion_id_flow(mock_context)
    chunks = generate.call_args.args[2]
    assert "event 0" in chunks[0]
    assert all("earlier event" not in chunk for chunk in chunks)
    assert rag.read_chunks_with_hashes(str(path)) == existing + [
        (summary, rag.hash_single_message(event))
        for summary, event in zip(["one", "two", "three"], events)]
    condense.assert_called_once()


def test_zero_lookback_includes_latest_message_after_storage_recovers(mocker, mock_context, tmp_path):
    path = str(tmp_path / "memories.json")
    mocker.patch.object(rag, "load_config", return_value={"lookbackStartTurn": 0, "chunkEstimatedTokenSize": 1})
    mock_context.messages = [{"role": "user", "content": f"event {i}"} for i in range(3)]
    tool = rag.SlowButQualityRAGTool()
    generate = mocker.patch.object(tool, "_summarize_memory_chunks", return_value=["a", "b", "c"])
    with patch.object(rag, "read_chunks_with_hashes", side_effect=PermissionError):
        tool.handle_discussion_id_flow(mock_context)
    generate.assert_not_called()
    tool.handle_discussion_id_flow(mock_context)
    assert rag.read_chunks_with_hashes(path) == [
        (text, rag.hash_single_message(event)) for text, event in zip("abc", mock_context.messages)]


def test_file_memory_preserves_literal_separators_and_resumes(mocker, mock_context, tmp_path):
    path = str(tmp_path / "memories.json")
    mocker.patch.object(rag, "load_config", return_value={
        "lookbackStartTurn": 1, "chunkEstimatedTokenSize": 1, "prompt": "[Memory_file]"})
    mocker.patch.object(rag, "get_endpoint_config", return_value={})
    mocker.patch.object(rag, "LlmHandlerService")
    tool = rag.SlowButQualityRAGTool()
    mocker.patch.object(tool.memory_service, "get_current_summary", return_value="")
    summaries = ["literal --rag_break-- text", "second summary", "third summary"]
    generate = mocker.patch.object(tool, "process_single_chunk", side_effect=summaries)
    mock_context.messages = [{"role": "user", "content": text}
                             for text in ["literal --ChunkBreak-- text", "second", "third"]]

    tool.handle_discussion_id_flow(mock_context)
    assert generate.call_count == 2
    assert "literal --ChunkBreak-- text" in generate.call_args_list[0].args[0]
    assert summaries[0] in generate.call_args_list[1].args[1]
    mock_context.messages.append({"role": "user", "content": "fourth"})
    tool.handle_discussion_id_flow(mock_context)
    assert generate.call_count == 3
    assert "third" in generate.call_args.args[0]
    assert rag.read_chunks_with_hashes(path) == [
        (summary, rag.hash_single_message(event)) for summary, event in zip(summaries, mock_context.messages)]
