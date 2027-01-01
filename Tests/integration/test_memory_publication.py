"""Follow incomplete memory proposals through normal consumers and subsequent turns."""

import json
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import pytest

from Middleware.common import instance_global_variables as state
from Middleware.exceptions.early_termination_exception import EarlyTerminationException
from Middleware.llmapis.handlers.base.base_api_transport import BaseApiTransport
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.utilities import config_utils, file_utils, recovery_utils, vector_db_utils as db
from Middleware.utilities.hashing_utils import hash_single_message
from Middleware.workflows.handlers.impl import memory_node_handler
from Middleware.workflows.managers import workflow_manager
from Middleware.workflows.models.execution_context import ExecutionContext
from Middleware.workflows.tools import slow_but_quality_rag_tool as rag
from Tests.integration.test_memory_maintenance import chunk_workflow


@pytest.fixture
def discussion(memory_example, monkeypatch):
    monkeypatch.setattr(state, "USERS", ["_example_tabletop_game_master_with_file_memory"])
    monkeypatch.setattr(recovery_utils, "_last_report", {})
    messages = [dict(role="user", content="Choose the blue palette."),
                dict(role="assistant", content="The palette is ready."),
                dict(role="user", content="Check contrast next.")]
    return ExecutionContext("turn", "plan", "plan", {}, messages, False, workflow_manager=Mock())


def fact(summary):
    return dict(title="Palette", summary=summary, entities=[], key_phrases=[])


@pytest.mark.parametrize("heading", ["# Project recap\n  ", "Project recap: "])
def test_recap_rejects_unfenced_history_then_saves_short_quote(discussion, mocker, heading):
    memory = config_utils.get_discussion_memory_file_path("plan")
    summary = config_utils.get_discussion_chat_summary_file_path("plan")
    Path(memory).write_text('[{"text_block":"Palette","hash":"new"}]')
    Path(summary).write_text('[{"text_block":"Earlier","hash":"prior"}]')
    discussion.config = dict(type="chatSummarySummarizer", minMemoriesPerSummary=1, prompt="[LATEST_MEMORIES]")
    quote = 'Next step was "Check contrast next."'
    mocker.patch.object(LLMDispatchService, "dispatch", side_effect=[
        heading + json.dumps(discussion.messages), quote])
    save = mocker.spy(memory_node_handler, "update_chunks_with_hashes")

    def recap():
        return memory_node_handler.MemoryNodeHandler(None, None, None, None, None, None).handle(discussion)

    assert recap() == "Earlier"
    save.assert_not_called()
    assert file_utils.read_chunks_with_hashes(summary) == [("Earlier", "prior")]
    assert recap() == recap() == quote
    save.assert_called_once()
    assert file_utils.read_chunks_with_hashes(summary) == [(quote, "new")]


@pytest.mark.parametrize("field", ["title", "entities", "key_phrases", "topics", "mixed", "multiline"])
def test_vector_fields_cannot_copy_every_turn_across_rows(discussion, mocker, field):
    db.initialize_vector_db("plan")
    settings = dict(vectorMemoryWorkflowName="extract", vectorMemoryIndexTopics=True)
    if field == "multiline":
        discussion.messages[0]["content"] += "\nCheck the contrast."
    selected = discussion.messages[:-1] if field == "multiline" else discussion.messages
    source = [message["content"] for message in selected]
    if field == "mixed":
        copies = [dict(fact("First"), title=source[0]), dict(fact("Second"), key_phrases=[source[1]]),
                  dict(fact("Third"), title=source[2])]
    elif field == "multiline":
        copies = [dict(fact("First"), title=source[0]), dict(fact("Second"), key_phrases=[source[1]])]
    else:
        copies = [dict(fact(f"Note {i}"), **{field: text if field == "title" else [text]})
                  for i, text in enumerate(source)]
    quote = dict(fact("Verify contrast."), title=source[-1])
    discussion.workflow_manager.run_custom_workflow.side_effect = [json.dumps(copies), json.dumps([quote])]
    store = mocker.spy(db, "store_vector_chunk")
    inputs = ([("\n".join(source), "new")], settings, discussion)
    assert rag.SlowButQualityRAGTool().generate_and_store_vector_memories(*inputs) == 0
    store.assert_not_called()
    assert db.get_vector_check_hash_history("plan") == []
    assert rag.SlowButQualityRAGTool().generate_and_store_vector_memories(*inputs) == 1
    assert db.get_vector_check_hash_history("plan") == ["new"]
    with closing(db.get_db_connection("plan")) as conn:
        assert [json.loads(row[0]) for row in conn.execute("SELECT metadata_json FROM memories")] == [quote]
        assert [row[0] for row in conn.execute("SELECT title FROM memories_fts")] == [source[-1]]


@pytest.mark.parametrize("step", ["embedding", "merge"])
def test_cancel_after_vector_commit_resumes_facts_once(discussion, mocker, step):
    db.initialize_vector_db("plan")
    path = Path(config_utils.get_discussion_state_document_file_path("plan"))
    path.write_text("Prior brief")
    settings = dict(vectorMemoryWorkflowName="extract", useStateDocument=True, stateDocumentWorkflowName="merge")
    interrupted = EarlyTerminationException("cancelled")
    run = discussion.workflow_manager.run_custom_workflow
    run.return_value = json.dumps(fact("Blue selected."))
    if step == "embedding":
        settings.update(embeddingEndpointName="embeddings")
        mocker.patch.object(rag, "EmbeddingService").return_value.get_embeddings.side_effect = interrupted
    else:
        run.side_effect = [run.return_value, interrupted]
    with pytest.raises(EarlyTerminationException):
        rag.SlowButQualityRAGTool().generate_and_store_vector_memories([("First", "a")], settings, discussion)
    assert path.read_text() == "Prior brief"
    assert db.get_vector_check_hash_history("plan") == ["a"]
    settings.pop("embeddingEndpointName", None)
    discussion.workflow_manager = Mock()
    resume = discussion.workflow_manager.run_custom_workflow
    resume.side_effect = [json.dumps(fact("Check contrast.")), "Blue selected. Check contrast.",
                          json.dumps(fact("Complete.")), "Blue selected. Contrast checked."]
    for chunk, bookmark in [("Second", "b"), ("Third", "c")]:
        assert rag.SlowButQualityRAGTool().generate_and_store_vector_memories(
            [(chunk, bookmark)], settings, discussion) == 1
    assert [call.kwargs["scoped_inputs"] for call in resume.call_args_list] == [
        ["Second"], ["- Blue selected.\n- Check contrast.", "Prior brief"],
        ["Third"], ["- Complete.", "Blue selected. Check contrast."]]
    assert path.read_text() == "Blue selected. Contrast checked."
    assert db.get_vector_check_hash_history("plan") == ["c", "b", "a"]
    with closing(db.get_db_connection("plan")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM pending_state_facts").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0] == 3


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("path,vector", [
    ("direct", False), ("fallback", False), ("fallback", True),
    ("rag", True), ("joined", True), ("joined", False),
    ("trim", False), ("concatenate", False), ("empty", False),
])
def test_capped_review_does_not_advance_group(chunk_workflow, tmp_path, monkeypatch, caplog, path, vector, stream):
    """Only the completed retry may update progress, even when capped output parses as JSON."""
    _, cursor, memory, messages, settings = chunk_workflow
    monkeypatch.setattr(recovery_utils, "_last_report", {})
    prior = cursor.read_text()
    old = memory.read_bytes()
    (tmp_path / "group").write_text(json.dumps([dict(type="QualityMemory")]))
    settings.update(fileMemoryWorkflowName="extract", vectorMemoryWorkflowName="extract",
                    useVectorForQualityMemory=vector, vectorMemoryMaxMessagesBetweenChunks=3)
    provider = dict(endpointName=settings["endpointName"], preset=settings["preset"])
    if path in ("rag", "joined"):
        target = "{agent1Input}" + ("--ChunkBreak--details" if path == "joined" else "")
        nodes = [dict(type="SlowButQualityRAG", ragTarget=target, ragType="conversation",
                      prompt="[TextChunk]", **provider)]
    else:
        nodes = [dict(type="Standard", prompt="{agent1Input}", **provider)]
        if path == "fallback":
            nodes.append(dict(type="ConditionalCustomWorkflow", conditionalKey="pass",
                              UseDefaultContentInsteadOfWorkflow="{agent1Output}"))
        elif path == "trim":
            nodes.append(dict(type="ConditionalCustomWorkflow", conditionalKey="pass", jinja2=True,
                              UseDefaultContentInsteadOfWorkflow="{{ agent1Output | trim }}"))
        elif path in ("concatenate", "empty"):
            nodes.append(dict(type="StringConcatenator", strings=["Note: ", "{agent1Output}"]))
    (tmp_path / "extract").write_text(json.dumps(nodes))
    requests = []

    def post(transport, url, payload, **kwargs):
        requests.append(payload["messages"][-1]["content"])
        joined = path == "joined"
        limited = len(requests) <= (4 if joined else 2)
        summary = "Rejected note" if limited else "Accepted note"
        text = json.dumps(fact(summary)) if vector else summary
        if path == "empty" and limited:
            text = ""
        if joined:
            text = text[:3] if len(requests) % 2 else text[3:]
        finish = "length" if limited and (not joined or len(requests) % 2) else "stop"
        return {"choices": [{"message": {"content": text}, "finish_reason": finish}]}

    monkeypatch.setattr(BaseApiTransport, "execute_non_streaming_post", post)
    for attempt in range(4):
        result = workflow_manager.WorkflowManager("parent").run_workflow(
            messages[:6 + attempt], "turn", discussionId="book", stream=stream)
        if stream:
            frames = [frame.strip() for frame in result]
            assert frames[-1] == "data: [DONE]"
            result = "".join(json.loads(frame.removeprefix("data: "))["choices"][0]["delta"].get("content") or ""
                             for frame in frames[:-1])
        assert result == "Reply"
        if attempt < 2:
            assert cursor.read_text() == prior and memory.read_bytes() == old
            if vector:
                assert db.get_vector_check_hash_history("book") == []
        if attempt == 2:
            assert cursor.read_text().splitlines() == [prior, hash_single_message(messages[5])]
    assert len(requests) == (8 if path == "joined" else 4)
    assert "event 3" in requests[0] and "event 6" in requests[-2 if path == "joined" else -1]
    assert cursor.read_text().splitlines() == [prior, hash_single_message(messages[5]), hash_single_message(messages[8])]
    if vector:
        assert db.get_vector_check_hash_history("book") == [hash_single_message(messages[i]) for i in (8, 5)]
        with closing(db.get_db_connection("book")) as conn:
            assert [row[0] for row in conn.execute("SELECT memory_text FROM memories")] == ["Accepted note"] * 2
    else:
        accepted = "Note: Accepted note" if path in ("concatenate", "empty") else "Accepted note"
        assert [text for text, _ in file_utils.read_chunks_with_hashes(str(memory))] == [
            "Earlier note", accepted, accepted]
    reports = [record for record in caplog.records if record.name == recovery_utils.__name__]
    assert len(reports) == 1 and reports[0].levelname == "ERROR"
    assert "Rejected note" not in reports[0].getMessage()


def test_only_forwarded_text_inherits_output_limit(discussion):
    """Empty capped text may still contribute to syntactically valid structured output."""
    from Middleware.models.generated_text import CappedText
    from Middleware.workflows.managers.workflow_variable_manager import WorkflowVariableManager

    render = WorkflowVariableManager().apply_variables
    discussion.messages = []
    discussion.agent_outputs = {"agent1Output": CappedText('{"selected":true}'), "agent2Output": "Ready"}
    discussion.agent_inputs = {"agent1Input": CappedText("")}
    discussion.workflow_config = {"nested": "{agent1Output}"}
    assert isinstance(render("[{agent1Input}]", discussion), CappedText)
    nested = render("{nested}", discussion)
    assert isinstance(nested, CappedText) and json.loads(nested) == {"selected": True}
    assert type(render("{agent2Output}", discussion)) is str
    discussion.config = {"jinja2": True}
    template = "{% if show %}{{ agent1Output }}{% else %}{{ agent2Output }}{% endif %}"
    assert type(render(template, discussion)) is str
    discussion.workflow_config["show"] = True
    assert isinstance(render(template, discussion), CappedText)
    template = "{% if show %}{{ agent1Input | trim }}{% else %}{{ agent2Output }}{% endif %}"
    assert isinstance(render(template, discussion), CappedText)
    discussion.workflow_config["show"] = False
    assert type(render(template, discussion)) is str


def test_tracking_failure_preserves_cancellation(discussion, mocker, caplog):
    db.initialize_vector_db("plan")
    settings = dict(vectorMemoryWorkflowName="extract", useStateDocument=True, stateDocumentWorkflowName="merge")
    discussion.workflow_manager.run_custom_workflow.side_effect = [
        json.dumps(fact("Selected.")), EarlyTerminationException("cancelled")]
    mocker.patch.object(db, "record_state_result", side_effect=OSError("storage detail"))
    with pytest.raises(EarlyTerminationException):
        rag.SlowButQualityRAGTool().generate_and_store_vector_memories([("First", "a")], settings, discussion)
    assert db.get_vector_check_hash_history("plan") == ["a"]
    assert "Cannot track missed facts" in caplog.text and "storage detail" not in caplog.text


def test_capped_state_merge_retains_facts_and_prior_brief(discussion, tmp_path, monkeypatch):
    """Use the real parser, RAG join and conditional fallback before optional state replacement."""
    db.initialize_vector_db("plan")
    path = Path(config_utils.get_discussion_state_document_file_path("plan"))
    path.write_text("Prior brief")
    monkeypatch.setattr(workflow_manager, "default_get_workflow_path", lambda name: tmp_path / name)
    settings = rag.load_config(rag.get_discussion_id_workflow_path())
    settings.update(vectorMemoryWorkflowName="extract", useStateDocument=True, stateDocumentWorkflowName="merge")
    provider = dict(endpointName=settings["endpointName"], preset=settings["preset"])
    (tmp_path / "extract").write_text(json.dumps([dict(type="Standard", prompt="{agent1Input}", **provider)]))
    (tmp_path / "merge").write_text(json.dumps([
        dict(type="SlowButQualityRAG", ragTarget="{agent1Input}", ragType="conversation",
             prompt="[TextChunk]", **provider),
        dict(type="ConditionalCustomWorkflow", conditionalKey="pass", UseDefaultContentInsteadOfWorkflow="{agent1Output}"),
    ]))
    requests = []
    replies = iter([json.dumps(fact("Selected.")), "Rejected brief",
                    json.dumps(fact("Checked.")), "New brief"])

    def post(transport, url, payload, **kwargs):
        requests.append(payload["messages"][-1]["content"])
        output = next(replies)
        return {"choices": [{"message": {"content": output},
                             "finish_reason": "length" if output == "Rejected brief" else "stop"}]}

    monkeypatch.setattr(BaseApiTransport, "execute_non_streaming_post", post)
    for source, bookmark, expected in [("First", "a", "Prior brief"), ("Second", "b", "New brief")]:
        discussion.workflow_manager = workflow_manager.WorkflowManager("parent")
        assert rag.SlowButQualityRAGTool().generate_and_store_vector_memories(
            [(source, bookmark)], settings, discussion) == 1
        assert path.read_text() == expected
    assert requests == ["First", "- Selected.", "Second", "- Selected.\n- Checked."]
    assert db.get_vector_check_hash_history("plan") == ["b", "a"]
    assert Path(str(path) + ".bak").read_text() == "Prior brief"


@pytest.mark.parametrize("reason", ["length", "stop"])
def test_streamed_fallback_keeps_buffered_finish_reason(chunk_workflow, tmp_path, monkeypatch, reason):
    from Middleware.services.response_builder_service import ResponseBuilderService

    _, _, _, messages, settings = chunk_workflow
    (tmp_path / "fallback").write_text(json.dumps([
        dict(type="Standard", endpointName=settings["endpointName"], preset=settings["preset"], prompt="Assess"),
        dict(type="ConditionalCustomWorkflow", conditionalKey="pass", UseDefaultContentInsteadOfWorkflow="{agent1Output}")
    ]))

    def post(transport, url, payload, **kwargs):
        return {"choices": [{"message": {"content": "Saved note"}, "finish_reason": reason}]}

    monkeypatch.setattr(BaseApiTransport, "execute_non_streaming_post", post)
    buffered = workflow_manager.WorkflowManager("fallback").run_workflow(messages[:3], "buf", discussionId="book")
    choice = ResponseBuilderService().build_openai_chat_completion_response(buffered)["choices"][0]
    assert choice["finish_reason"] == reason and choice["message"]["content"] == "Saved note"
    frames = list(workflow_manager.WorkflowManager("fallback").run_workflow(
        messages[:3], "sse", discussionId="book", stream=True))
    assert frames[-1].strip() == "data: [DONE]"
    choices = [json.loads(frame.removeprefix("data: "))["choices"][0] for frame in frames[:-1]]
    assert "".join(item["delta"].get("content") or "" for item in choices) == "Saved note"
    assert choices[-1]["finish_reason"] == reason
