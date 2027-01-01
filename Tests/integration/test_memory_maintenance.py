"""Verify memory retries and ordinary replies with isolated files and offline providers."""

import json
from pathlib import Path

import pytest
from requests.exceptions import ConnectionError

from Middleware.api.workflow_gateway import handle_user_prompt
from Middleware.common import instance_global_variables as state
from Middleware.llmapis.handlers.base.base_api_transport import BaseApiTransport
from Middleware.llmapis.llm_api import LlmApiService
from Middleware.models.generated_text import CappedText
from Middleware.utilities import config_utils, file_utils, vector_db_utils
from Middleware.utilities.hashing_utils import hash_single_message
from Middleware.workflows.managers import workflow_manager, workflow_variable_manager
from Middleware.workflows.models.execution_context import active_chunk
from Middleware.workflows.tools import slow_but_quality_rag_tool as rag


_TABLETOP = "_example_tabletop_game_master_with_file_memory"
_PROJECT = "_example_project_manager_with_vector_memory"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", ["file", "summary", "vector"])
def test_reply_and_recovery_after_memory_transport_failure(memory_example, monkeypatch, stream, failure):
    """Retry the same pending source across follow-ups using the shipped memory workflows."""
    monkeypatch.setattr(state, "USERS", [_PROJECT if failure == "vector" else _TABLETOP])
    attempts = []
    prompts = []
    note = "The clue reads { and {Discussion_Id} [CHAT_SUMMARY]."
    recap = "A seal marked } [LATEST_MEMORIES] {Discussion_Id}."

    def post(transport, url, payload, **kwargs):
        messages = payload["messages"]
        system, prompt = messages[0]["content"], messages[-1]["content"]
        if "JSON array" in system:
            step = "vector"
            text = json.dumps([dict(title="Storage", summary="SQLite works offline.", entities=[], key_phrases=[])])
        elif "project brief" in system:
            step, text = "brief", "SQLite works offline."
        elif "scene note" in system:
            step, text = "file", note
        else:
            step, text = "summary", recap
        if step == failure:
            attempts.append(prompt)
            if len(attempts) <= 2:
                raise ConnectionError("memory unavailable")
        if step == "summary":
            assert note in prompt
        return {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]}

    original = LlmApiService.get_response_from_llm

    def respond(provider, conversation, **kwargs):
        if provider._endpoint_name == "Memory-Generation-Endpoint":
            assert not provider.stream
            return original(provider, conversation, **kwargs)
        assert provider._endpoint_name == "Responder-Endpoint"
        prompts.append(conversation)
        reply = f"Ready {len(prompts)}."
        if provider.stream:
            return (dict(token=text, finish_reason=end) for text, end in [(reply, None), ("", "stop")])
        return reply

    monkeypatch.setattr(BaseApiTransport, "execute_non_streaming_post", post)
    monkeypatch.setattr(LlmApiService, "get_response_from_llm", respond)
    history = [dict(role="system", content="[DiscussionId]notes[/DiscussionId]")]
    for index in range(7):
        message = f"SQLite question {index}"
        history.append(dict(role="user", content=message))
        result = handle_user_prompt(str(index), [turn.copy() for turn in history], stream=stream)
        if stream:
            frames = [frame.strip() for frame in result]
            assert frames[-1] == "data: [DONE]"
            result = "".join(json.loads(frame.removeprefix("data: "))["choices"][0]["delta"].get("content") or ""
                             for frame in frames[:-1])
        assert result == f"Ready {index + 1}."
        assert message in prompts[-1][-1]["content"]
        assert "memory unavailable" not in str(prompts[-1])
        history.append(dict(role="assistant", content=result))

    assert len(attempts) >= 3
    for attempt in attempts[:3]:
        assert (note if failure == "summary" else "SQLite question 0") in attempt
    assert ("SQLite works offline." if failure == "vector" else recap) in prompts[-1][0]["content"]
    if failure == "summary":
        assert recap in attempts[-1]


@pytest.fixture
def chunk_workflow(memory_example, tmp_path, monkeypatch):
    """Use the ordinary child loader with synthetic workflow files and separate cursor storage."""
    monkeypatch.setattr(state, "USERS", [_TABLETOP])
    monkeypatch.setattr(workflow_manager, "default_get_workflow_path", lambda name: tmp_path / name)
    parent = [
        dict(type="ConversationChunkProcessor", id="notes", chunkSize=3, lookbackMessages=0,
             workflowName="group", cursorDirectory=str(tmp_path)),
        dict(type="StaticResponse", content="Reply"),
    ]
    (tmp_path / "parent").write_text(json.dumps(parent))
    (tmp_path / "review").write_text(json.dumps([dict(type="QualityMemory")]))
    settings = rag.load_config(rag.get_discussion_id_workflow_path())
    settings.update(lookbackStartTurn=0, maxMessagesBetweenChunks=3)
    monkeypatch.setattr(rag, "load_config", lambda path: settings)
    messages = [dict(role="user", content=f"event {i}") for i in range(10)]
    cursor = tmp_path / "chunk_cursor_notes_book.txt"
    memory = Path(config_utils.get_discussion_memory_file_path("book"))
    prior = hash_single_message(messages[2])
    memory.write_text(json.dumps([dict(text_block="Earlier note", hash=prior)]))
    cursor.write_text(prior)

    def run(count):
        manager = workflow_manager.WorkflowManager("parent")
        assert manager.run_workflow(messages[:count], "turn", discussionId="book") == "Reply"
        assert active_chunk.get() is None

    return run, cursor, memory, messages, settings


@pytest.mark.parametrize("failure", ["read", "write", "capped", "malformed"])
def test_pending_group_stops_before_later_actions_and_recovers(chunk_workflow, tmp_path, monkeypatch, failure):
    """Preserve prior-format progress and catch up in order once the child succeeds."""
    run, cursor, memory, messages, settings = chunk_workflow
    effect = tmp_path / "effect.txt"
    (tmp_path / "group").write_text(json.dumps([
        dict(type="CustomWorkflow", workflowName="review"),
        dict(type="SaveCustomFile", filepath=str(effect), mode="append", content="done"),
    ]))
    if failure == "malformed":
        settings.update(useVectorForQualityMemory=True, vectorMemoryMaxMessagesBetweenChunks=3)
    prior = hash_single_message(messages[2])
    unavailable = True

    def process(provider, conversation, **kwargs):
        prompt = conversation[-1]["content"]
        if failure == "malformed":
            return "incomplete" if unavailable else "[]"
        if failure == "capped" and unavailable:
            return CappedText("incomplete")
        return "First note" if "event 3" in prompt else "Next note"

    def access(*args, **kwargs):
        if unavailable:
            raise PermissionError
        return getattr(file_utils, operation)(*args, **kwargs)

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", process)
    if failure in ("read", "write"):
        operation = "read_chunks_with_hashes" if failure == "read" else "update_chunks_with_hashes"
        monkeypatch.setattr(rag, operation, access)

    for count in (6, 9):
        run(count)
        assert cursor.read_text() == prior
        assert not effect.exists()
        assert file_utils.read_chunks_with_hashes(str(memory)) == [("Earlier note", prior)]
    unavailable = False
    run(9)
    run(10)
    hashes = [hash_single_message(messages[i]) for i in (2, 5, 8)]
    assert cursor.read_text().splitlines() == hashes
    assert effect.read_text().count("done") == 2
    if failure != "malformed":
        assert file_utils.read_chunks_with_hashes(str(memory)) == list(zip(["Earlier note", "First note", "Next note"],
                                                                         hashes))


def test_partial_vector_group_retries_only_the_unfinished_suffix(chunk_workflow, tmp_path, monkeypatch):
    """Keep a short remainder eligible without duplicating a fact or a later action."""
    run, cursor, _, messages, settings = chunk_workflow
    settings.update(useVectorForQualityMemory=True, vectorMemoryMaxMessagesBetweenChunks=3,
                    vectorMemoryChunkEstimatedTokenSize=6)
    effect = tmp_path / "effect.txt"
    (tmp_path / "group").write_text(json.dumps([
        dict(type="QualityMemory"),
        dict(type="SaveCustomFile", filepath=str(effect), mode="append", content="done"),
    ]))
    prompts = []
    responses = iter(["First fact", None, None, "Second fact"])

    def respond(provider, conversation, **kwargs):
        prompts.append(conversation[-1]["content"])
        summary = next(responses)
        if not summary:
            return "incomplete"
        return json.dumps([dict(title="Board", summary=summary, entities=[], key_phrases=[])])

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", respond)
    prior, first, last = [hash_single_message(messages[i]) for i in (2, 3, 5)]
    for count in (6, 7):
        run(count)
        assert cursor.read_text() == prior
        assert vector_db_utils.get_vector_check_hash_history("book") == [first]
        assert not effect.exists()

    run(8)
    run(8)
    assert len(prompts) == 4 and prompts[1] == prompts[2] == prompts[3]
    assert "event 3" in prompts[0] and "event 3" not in prompts[1]
    assert "event 4" in prompts[1] and "event 5" in prompts[1]
    assert cursor.read_text().splitlines() == [prior, last]
    assert vector_db_utils.get_vector_check_hash_history("book") == [last, first]
    facts = vector_db_utils.search_memories_by_keyword("book", "Board")
    assert sorted(row["memory_text"] for row in facts) == ["First fact", "Second fact"]
    assert effect.read_text().count("done") == 1


def test_memory_failure_after_independent_write_does_not_replay_it(chunk_workflow, tmp_path, monkeypatch, caplog):
    run, cursor, _, messages, _ = chunk_workflow
    effect = tmp_path / "effect.txt"
    (tmp_path / "group").write_text(json.dumps([
        dict(type="SaveCustomFile", filepath=str(effect), mode="append", content="done"),
        dict(type="CustomWorkflow", workflowName="review"),
    ]))
    monkeypatch.setattr(LlmApiService, "get_response_from_llm", lambda *args, **kwargs: "")
    run(6)
    run(7)
    assert cursor.read_text().splitlines()[-1] == hash_single_message(messages[5])
    assert effect.read_text().count("done") == 1
    assert "without a group retry" in caplog.text


@pytest.mark.parametrize("template", ["direct", "workflow", "user", "nested"])
def test_file_and_condensation_prompts_keep_literals_separate(chunk_workflow, tmp_path, monkeypatch, template):
    """Render workflow variables without substituting placeholders from the stored data."""
    run, _, memory, messages, settings = chunk_workflow
    group = dict(nodes=[dict(type="QualityMemory")])
    note = "Old } {Discussion_Id} [TextChunk] [Chat_Summary] [Memories_Before_Memories_to_Condense]"
    previous = hash_single_message(messages[2])
    memory.write_text(json.dumps([dict(text_block=note, hash=previous)]))
    settings.update(prompt="Read {Discussion_Id}: [Memory_file] then [TextChunk]",
                    condenseMemories=True, memoriesBeforeCondensation=2,
                    condenseMemoriesPrompt="Combine {Discussion_Id}: [MemoriesToCondense]")
    if template != "direct":
        variables = dict(memoryPrompt="Read {Discussion_Id}: [TextChunk] [Full_Memory_file]",
                         condensePrompt="Combine {Discussion_Id}: [TextChunk]")
        if template == "nested":
            variables = dict(templates=[variables])
            settings.update(prompt="Read {Discussion_Id}: [Memory_file] then {templates[0][memoryPrompt]}",
                            condenseMemoriesPrompt="{templates[0][condensePrompt]}")
        else:
            settings.update(prompt="Read {Discussion_Id}: [Memory_file] then {memoryPrompt}",
                            condenseMemoriesPrompt="{condensePrompt}")
        if template == "user":
            monkeypatch.setattr(workflow_variable_manager, "get_user_config",
                                lambda: {"userWideWorkflowVariables": variables})
        else:
            group.update(variables)
    messages[3]["content"] += " {Discussion_Id} [TextChunk]"
    (tmp_path / "group").write_text(json.dumps(group))
    prompts = []

    def respond(provider, conversation, **kwargs):
        prompts.append(conversation[-1]["content"])
        return "New { [TextChunk]" if len(prompts) == 1 else "Combined"

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", respond)
    run(6)
    assert prompts[0].startswith(f"Read book: {note} then ")
    assert "event 3 {Discussion_Id} [TextChunk]" in prompts[0]
    if template != "direct":
        assert prompts[0].endswith("[Full_Memory_file]")
    assert prompts[1] == f"Combine book: {note}\n--------------\nNew {{ [TextChunk]"
    assert file_utils.read_chunks_with_hashes(str(memory)) == [("Combined", hash_single_message(messages[5]))]


def test_chunk_child_propagates_cancellation_and_releases_retry_state(chunk_workflow, tmp_path, monkeypatch):
    """Respect cancellation, release the memory lock and restore the enclosing execution scope."""
    from Middleware.exceptions.early_termination_exception import EarlyTerminationException

    run, cursor, _, messages, _ = chunk_workflow
    (tmp_path / "group").write_text(json.dumps([dict(type="QualityMemory")]))

    def cancel(*args, **kwargs):
        raise EarlyTerminationException("cancelled")

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", cancel)
    with pytest.raises(EarlyTerminationException):
        run(6)
    assert active_chunk.get() is None
    assert cursor.read_text() == hash_single_message(messages[2])
    assert not rag._get_condensation_lock("book").locked()
    monkeypatch.setattr(LlmApiService, "get_response_from_llm", lambda *args, **kwargs: "Recovered")
    run(6)
    assert cursor.read_text().splitlines()[-1] == hash_single_message(messages[5])


def test_compaction_reuses_cache_across_provider_failures(memory_example, tmp_path, monkeypatch):
    """Use a prior summary until the configured provider can produce a complete replacement."""
    from Middleware.exceptions.invalid_llm_response_error import InvalidLlmResponseError
    from Middleware.workflows.handlers.impl import context_compactor_handler as compactor

    monkeypatch.setattr(state, "USERS", [_TABLETOP])
    monkeypatch.setattr(compactor, "_compactor_locks", {})
    workflow = tmp_path / "compact.json"
    workflow.write_text(json.dumps([dict(type="ContextCompactor")]))
    settings = dict(lookbackStartTurn=0, recentContextTokens=3, oldContextTokens=500,
                    endpointName="Memory-Generation-Endpoint", preset="Memory-Generation-Endpoint")
    monkeypatch.setattr(compactor.ContextCompactorHandler, "_load_settings", lambda self: settings)
    path = Path(config_utils.get_discussion_context_compactor_old_file_path("book"))
    path.write_text(json.dumps([dict(text_block="Accepted", hash="prior")]))
    before = path.read_bytes()
    results = iter([ConnectionError(), InvalidLlmResponseError(), "Recovered"])

    def respond(*args, **kwargs):
        result = next(results)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", respond)
    for count in (4, 5, 6):
        manager = workflow_manager.WorkflowManager("compact", path_finder_func=lambda name: workflow)
        messages = [dict(role="user", content=f"archived event {i}") for i in range(count)]
        output = manager.run_workflow(messages, "turn", discussionId="book")
        if count < 6:
            assert "Accepted" in output
            assert path.read_bytes() == before
        else:
            assert "Recovered" in output
            assert file_utils.read_chunks_with_hashes(str(path))[0][0] == "Recovered"
