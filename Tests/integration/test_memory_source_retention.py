"""Check automatic memory writes against synthetic conversation echoes."""

import json
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from Middleware.common import instance_global_variables as state
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.utilities import config_utils, file_utils, vector_db_utils
from Middleware.workflows.handlers.impl import context_compactor_handler, memory_node_handler
from Middleware.workflows.models.execution_context import ExecutionContext
from Middleware.workflows.tools import slow_but_quality_rag_tool as rag


@pytest.fixture
def discussion(memory_example, monkeypatch):
    """Use an owned discussion with a recent turn excluded from the selected chunk."""
    monkeypatch.setattr(state, "USERS", ["_example_project_manager_with_vector_memory"])
    messages = [dict(role="user", content="Source alpha {blue}"),
                dict(role="assistant", content="Source beta"),
                dict(role="user", content="Continue")]
    return ExecutionContext("turn", "memory", "pilot", {}, messages, False, workflow_manager=Mock())


@pytest.mark.parametrize("wrapper", ["{}", 'Brief: "{}".'])
def test_file_and_rolling_summary_skip_echo_then_resume(discussion, mocker, wrapper):
    """Keep prior-format bookmarks through rejected output and load them again on retry."""
    memory = config_utils.get_discussion_memory_file_path("pilot")
    summary = config_utils.get_discussion_chat_summary_file_path("pilot")
    for path in (memory, summary):
        Path(path).write_text('[{"text_block":"Earlier","hash":"old"}]')
    source = "Source alpha {blue}\nSource beta"
    inputs = ([source], [(source, "new")], "", "[TextChunk]", {}, discussion)
    file_save = mocker.spy(rag, "update_chunks_with_hashes")
    summary_save = mocker.spy(memory_node_handler, "update_chunks_with_hashes")
    mocker.patch.object(rag.SlowButQualityRAGTool, "_summarize_memory_chunks",
                        side_effect=[[wrapper.format(source)], ['The setting is "{blue}".']])
    assert not rag.SlowButQualityRAGTool().process_new_memory_chunks(*inputs)
    file_save.assert_not_called()
    assert rag.SlowButQualityRAGTool().process_new_memory_chunks(*inputs)
    assert file_utils.read_chunks_with_hashes(memory) == [("Earlier", "old"), ('The setting is "{blue}".', "new")]

    discussion.config = dict(type="chatSummarySummarizer", minMemoriesPerSummary=1, prompt="[LATEST_MEMORIES]")
    mocker.patch.object(LLMDispatchService, "dispatch", side_effect=[
        wrapper.format("User: Source alpha {blue}\r\nAssistant: Source beta\r\nUser: Continue"), "Blue selected."])
    assert memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None).handle(discussion) == "Earlier"
    summary_save.assert_not_called()
    assert memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None).handle(discussion) == "Blue selected."
    assert file_utils.read_chunks_with_hashes(summary) == [("Blue selected.", "new")]


@pytest.mark.parametrize("field", ["summary", "entities"])
def test_vector_chunk_rejects_echo_and_drops_unused_fields_before_storage(discussion, mocker, field):
    """Reject the whole extraction before SQL, then merge only a generated state document."""
    db = vector_db_utils
    db.initialize_vector_db("pilot")
    path = Path(config_utils.get_discussion_state_document_file_path("pilot"))
    path.write_text("Original")
    backup = Path(str(path) + ".bak")
    save = mocker.spy(rag, "write_plain_text_file")
    store = mocker.spy(db, "store_vector_chunk")
    config = dict(vectorMemoryWorkflowName="extract", useStateDocument=True, stateDocumentWorkflowName="merge")
    source = "Source alpha {blue}\nSource beta"
    record = dict(title="Settings", summary="Selected blue.", entities=["Blue"], key_phrases=[])
    unsafe = {**record, field: source if field == "summary" else [source]}
    extra = dict(record, topics=["Unindexed"], raw=discussion.messages, entities=["Blue", discussion.messages])
    discussion.workflow_manager.run_custom_workflow.side_effect = [
        json.dumps([record, unsafe]), json.dumps(extra), "# Brief\n" + source,
        json.dumps(record), "New brief"]
    inputs = ([(source, "first")], config, discussion)
    assert rag.SlowButQualityRAGTool().generate_and_store_vector_memories(*inputs) == 0
    store.assert_not_called()
    assert db.get_vector_check_hash_history("pilot") == []
    assert rag.SlowButQualityRAGTool().generate_and_store_vector_memories(*inputs) == 1
    assert store.call_args.args[1] == [record]
    with closing(db.get_db_connection("pilot")) as conn:
        assert json.loads(conn.execute("SELECT metadata_json FROM memories").fetchone()[0]) == record
        assert conn.execute("SELECT entities FROM memories_fts").fetchone()[0] == "Blue"
    save.assert_not_called()
    assert path.read_text() == "Original" and not backup.exists()
    assert db.get_vector_check_hash_history("pilot") == ["first"]
    assert rag.SlowButQualityRAGTool().generate_and_store_vector_memories(
        [("Another turn", "second")], config, discussion) == 1
    assert path.read_text() == "New brief" and backup.read_text() == "Original"


@pytest.mark.parametrize("rejected", [
    ["user: Continue\nassistant: Source gamma"],
    ["Old summary", "Source alpha {blue}\nSource beta"],
    ["Old summary", "Past events", "User: Source alpha {blue}\nAssistant: Source beta"],
], ids=["old", "neutral", "oldest"])
def test_compactor_keeps_previous_boundaries_on_echo(discussion, mocker, rejected):
    """Withhold both publications and allow the same boundaries to be processed again."""
    handler = context_compactor_handler.ContextCompactorHandler(None, None)
    discussion.messages.extend([dict(role="assistant", content="Source gamma"), dict(role="user", content="Now")])
    mocker.patch.object(handler, "_call_llm", side_effect=rejected + ["Old summary", "Past events", "Oldest summary"])
    save = mocker.spy(handler, "_save_state")
    args = (discussion, {}, discussion.messages, dict(old_start_idx=2, recent_start_idx=4), [], [], True, "pilot")
    handler._run_compaction(*args)
    save.assert_not_called()
    handler._run_compaction(*args)
    old = config_utils.get_discussion_context_compactor_old_file_path("pilot")
    oldest = config_utils.get_discussion_context_compactor_oldest_file_path("pilot")
    assert file_utils.read_chunks_with_hashes(old)[0][0] == "Old summary"
    assert file_utils.read_chunks_with_hashes(oldest)[0][0] == "Oldest summary"


@pytest.mark.parametrize("wrapper", [
    "{}",
    "```json\n{}\n```",
    "[Summary]\n```json\n{}\n```",
    '[{{"role": "user", "content": "Earlier"}}]\n~~~json\n{}\n~~~',
], ids=["plain", "fenced", "heading", "earlier-list"])
def test_condensation_rejects_message_list_and_accepts_quoted_code(discussion, mocker, wrapper):
    """Reject an entire serialized history without preventing useful literal quotations."""
    memory = config_utils.get_discussion_memory_file_path("pilot")
    original = [("Earlier", "old"), ("Later", "new")]
    file_utils.update_chunks_with_hashes(original, memory, mode="overwrite")
    discussion.messages[0]["content"] = "print({1, 2})"
    text = "Use `print({1, 2})` to display the set."
    settings = dict(condenseMemories=True, memoriesBeforeCondensation=2)
    mocker.patch.object(rag, "get_endpoint_config", return_value={})
    mocker.patch.object(rag, "LlmHandlerService")
    mocker.patch.object(rag.SlowButQualityRAGTool, "process_single_chunk",
                        side_effect=[wrapper.format(json.dumps(discussion.messages)), text])
    save = mocker.spy(rag, "update_chunks_with_hashes")
    tracker = mocker.spy(rag, "write_condensation_tracker")
    rag.SlowButQualityRAGTool().condense_memories("pilot", settings, discussion)
    save.assert_not_called()
    tracker.assert_not_called()
    assert file_utils.read_chunks_with_hashes(memory) == original
    rag.SlowButQualityRAGTool().condense_memories("pilot", settings, discussion)
    assert file_utils.read_chunks_with_hashes(memory) == [(text, "new")]
    assert tracker.call_args.args[1] == {"lastCondensationHash": "new"}
