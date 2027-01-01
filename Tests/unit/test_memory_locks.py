"""Exercise competing memory requests in a deterministic order."""

from weakref import WeakValueDictionary

import pytest

from Middleware.utilities.hashing_utils import hash_single_message
from Middleware.workflows.handlers.impl import context_compactor_handler as compactor
from Middleware.workflows.models.execution_context import ExecutionContext
from Middleware.workflows.tools import slow_but_quality_rag_tool as rag


@pytest.fixture
def context():
    return ExecutionContext(request_id="turn", workflow_id="notes", discussion_id="book", config={},
                            messages=[dict(role="user", content=f"event {i}") for i in range(4)],
                            stream=False, api_key_hash="scope")


@pytest.mark.parametrize("module,kind", [(rag, "condensation"), (compactor, "compactor")])
def test_live_lock_survives_cache_pressure_and_scopes_users(mocker, module, kind):
    """Keep one lock per live discussion even before acquisition or with all cache slots busy."""
    cache = {}
    mocker.patch.object(module, f"_{kind}_locks", cache)
    mocker.patch.object(module, f"_live_{kind}_locks", WeakValueDictionary())
    mocker.patch.object(module, f"_MAX_{kind.upper()}_LOCKS", 1)
    get_lock = getattr(module, f"_get_{kind}_lock")
    pending = get_lock("book")
    with get_lock("other"):
        assert get_lock("book") is pending
        scoped = get_lock("book", "scope")
        assert get_lock("book", "scope") is scoped
        assert scoped is not pending and scoped is not get_lock("book", "another")
        assert len(cache) == 1


@pytest.mark.parametrize("completed", [3, 4])
def test_file_waiter_processes_only_unfinished_messages(mocker, context, completed):
    """A competing writer commits a batch just before this request acquires the lock."""
    tool = rag.SlowButQualityRAGTool()
    saved = []
    lock = mocker.Mock()
    previous = ("Accepted", hash_single_message(context.messages[completed - 1]))

    def finish_batch(**kwargs):
        saved.append(previous)
        return True

    lock.acquire.side_effect = finish_batch
    lookup = mocker.patch.object(rag, "_get_condensation_lock", return_value=lock)
    mocker.patch.object(rag, "get_discussion_id_workflow_path", return_value="settings")
    mocker.patch.object(rag, "load_config", return_value=dict(lookbackStartTurn=0, maxMessagesBetweenChunks=1))
    mocker.patch.object(rag, "get_discussion_memory_file_path", return_value="notes")
    mocker.patch.object(rag.os.path, "exists", return_value=True)
    mocker.patch.object(rag, "read_chunks_with_hashes", side_effect=lambda *a, **kw: saved.copy())

    def save(rows, *args, **kwargs):
        saved[:] = rows

    mocker.patch.object(rag, "update_chunks_with_hashes", side_effect=save)
    summarize = mocker.patch.object(tool, "_summarize_memory_chunks", return_value=["New note"])
    tool.handle_discussion_id_flow(context)
    if completed == 4:
        summarize.assert_not_called()
        assert saved == [previous]
    else:
        chunks = summarize.call_args.args[2]
        assert len(chunks) == 1 and "event 3" in chunks[0] and "event 2" not in chunks[0]
        assert saved == [previous, ("New note", hash_single_message(context.messages[-1]))]
    lookup.assert_called_once_with("book", "scope")
    lock.release.assert_called_once()


def test_compactor_observes_boundaries_saved_before_acquisition(mocker, context):
    """A matching Old boundary published by another request requires no regeneration."""
    handler = compactor.ContextCompactorHandler(None, None)
    mocker.patch.object(handler, "_load_settings", return_value=dict(lookbackStartTurn=0, recentContextTokens=0))
    mocker.patch.object(handler, "_state_filepath", side_effect=lambda discussion, section, key: section)
    saved = {"old": [], "oldest": []}
    mocker.patch.object(compactor, "read_chunks_with_hashes", side_effect=lambda path, **kw: saved[path])
    write = mocker.patch.object(compactor, "update_chunks_with_hashes")
    generate = mocker.patch.object(handler, "_call_llm", return_value="Duplicate")
    lock = mocker.Mock()

    def finish_compaction(**kwargs):
        saved["old"] = [("Accepted", hash_single_message(context.messages[-1])),
                        ("__boundary__", "0:" + hash_single_message(context.messages[0]))]
        return True

    lock.acquire.side_effect = finish_compaction
    lookup = mocker.patch.object(compactor, "_get_compactor_lock", return_value=lock)
    assert "Accepted" in handler.handle(context)
    generate.assert_not_called()
    write.assert_not_called()
    lookup.assert_called_once_with("book", "scope")
    lock.release.assert_called_once()


def test_busy_compactor_does_not_initialize_missing_cache(mocker, context):
    """Return the readable section while the writer prepares its first Oldest save."""
    handler = compactor.ContextCompactorHandler(None, None)
    mocker.patch.object(handler, "_load_settings", return_value={})
    mocker.patch.object(handler, "_state_filepath", side_effect=lambda discussion, section, key: section)
    mocker.patch.object(compactor, "discussion_path_is_missing", side_effect=lambda path: path == "oldest")
    read = mocker.patch.object(compactor, "read_chunks_with_hashes", return_value=[("Accepted", "prior")])
    mocker.patch.object(compactor, "_compactor_locks", {})
    mocker.patch.object(compactor, "_live_compactor_locks", WeakValueDictionary())
    with compactor._get_compactor_lock("book", "scope"):
        assert handler.handle(context) == "<context_compactor_old>Accepted</context_compactor_old>"
    read.assert_called_once_with("old", encryption_key=None)
