"""Verify chunk publication against a real discussion database."""

import json
from contextlib import closing
from unittest.mock import Mock

import pytest

from Middleware.common import instance_global_variables
from Middleware.models.generated_text import CappedText
from Middleware.utilities import vector_db_utils as db
from Middleware.workflows.models.execution_context import ExecutionContext
from Middleware.workflows.tools.slow_but_quality_rag_tool import SlowButQualityRAGTool


@pytest.mark.parametrize("failure", ["second_record", "bookmark"])
def test_retry_publishes_one_complete_chunk(memory_example, failure):
    """Preserve prior work when a valid sibling or the progress write fails.

    Args:
        memory_example: Selected temporary discussion and legacy directories.
        failure: Operation rejected by the synthetic database.
    """
    discussion = "pilot"
    db.initialize_vector_db(discussion)
    assert db.add_memory_to_vector_db(discussion, "Prior", '{}') == 1
    assert db.add_vector_check_hash(discussion, "old")
    records = [dict(title="Pilot", summary=text, entities=[], key_phrases=[], topics=["packaging"])
               for text in ("First", "Second")]
    with closing(db.get_db_connection(discussion)) as conn:
        target = "memories WHEN NEW.memory_text = 'Second'" if failure == "second_record" else "vector_memory_hash_log"
        conn.execute(f"CREATE TRIGGER refuse BEFORE INSERT ON {target} BEGIN SELECT RAISE(ABORT, 'paused'); END")

    assert db.store_vector_chunk(discussion, records, "new", index_topics=True) == []
    assert db.get_vector_check_hash_history(discussion) == ["old"]
    with closing(db.get_db_connection(discussion)) as conn:
        assert [row[0] for row in conn.execute("SELECT memory_text FROM memories")] == ["Prior"]
        assert conn.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0] == 1
        conn.execute("DROP TRIGGER refuse")

    assert db.store_vector_chunk(discussion, records, "new", index_topics=True) == [(2, "First"), (3, "Second")]
    assert db.get_vector_check_hash_history(discussion) == ["new", "old"]
    assert {row["memory_text"] for row in db.search_memories_by_keyword(discussion, "packaging")} == {"First", "Second"}


def test_merge_picks_up_missed_facts_in_order_without_repeating_extraction(memory_example, monkeypatch):
    """A later scheduled merge includes pending updates once, scoped to its profile."""
    db.initialize_vector_db("plan")
    config = dict(vectorMemoryWorkflowName="extract", useStateDocument=True, stateDocumentWorkflowName="brief")
    manager = Mock()
    context = ExecutionContext("turn", "plan", "plan", {}, [], False, workflow_manager=manager)
    updates = [
        ("pilot", "Use local storage.", ""),
        ("pilot", "Use SQLite.", CappedText("Unfinished")),
        ("other", "Deadline confirmed.", "Deadline set."),
        ("pilot", "Owner confirmed.", "SQLite and owner confirmed."),
        ("pilot", "Testing complete.", "Testing complete."),
    ]
    batches = []
    for number, (profile, fact, brief) in enumerate(updates):
        monkeypatch.setattr(instance_global_variables, "USERS", [profile])
        record = dict(title="Plan", summary=fact, entities=[], key_phrases=[])
        manager.run_custom_workflow.side_effect = [json.dumps(record), brief]
        chunk = [(f"Source {number}", str(number))]
        assert SlowButQualityRAGTool().generate_and_store_vector_memories(chunk, config, context) == 1
        batches.append(manager.run_custom_workflow.call_args.kwargs["scoped_inputs"][0])

    assert batches == [
        "- Use local storage.",
        "- Use local storage.\n- Use SQLite.",
        "- Deadline confirmed.",
        "- Use local storage.\n- Use SQLite.\n- Owner confirmed.",
        "- Testing complete.",
    ]
    assert manager.run_custom_workflow.call_count == 2 * len(updates)
    assert db.get_vector_check_hash_history("plan") == ["4", "3", "2", "1", "0"]
    with closing(db.get_db_connection("plan")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pending_state_facts").fetchone()[0] == 0


def test_merge_preserves_facts_marked_pending_during_generation(memory_example, monkeypatch):
    """A successful merge can acknowledge only the missed updates it received."""
    monkeypatch.setattr(instance_global_variables, "USERS", ["pilot"])
    db.initialize_vector_db("plan")
    config = dict(useStateDocument=True, stateDocumentWorkflowName="brief")
    context = ExecutionContext("turn", "plan", "plan", {}, [], False, workflow_manager=Mock())
    tool = SlowButQualityRAGTool()
    facts = [(db.add_memory_to_vector_db("plan", text, "{}"), text)
             for text in ("First", "Second", "Third", "Fourth")]
    batches = []

    def merge(*, scoped_inputs, **kwargs):
        batch = scoped_inputs[0]
        batches.append(batch)
        if batch == "- First\n- Third":
            tool._merge_stored_facts(config, context, [facts[1]], "Source")
            return "First and third merged."
        return "Done." if batch.endswith("Fourth") else ""

    context.workflow_manager.run_custom_workflow.side_effect = merge
    for index in (0, 2, 3):
        tool._merge_stored_facts(config, context, [facts[index]], "Source")

    assert batches == ["- First", "- First\n- Third", "- First\n- Second", "- Second\n- Fourth"]


def test_unreadable_progress_does_not_look_like_an_empty_discussion(memory_example, monkeypatch):
    """Keep ordinary reader fallback while writers require an established starting point."""
    monkeypatch.setattr(db, "get_db_connection", lambda *args, **kwargs: None)
    assert db.get_vector_check_hash_history("plan") == []
    with pytest.raises(OSError):
        db.get_vector_check_hash_history("plan", require_read=True)
