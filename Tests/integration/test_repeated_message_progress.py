"""Check conversation progress when several groups end with the same content."""

import hashlib
import json
import re

import pytest

from Middleware.api.workflow_gateway import handle_user_prompt
from Middleware.common import instance_global_variables as state
from Middleware.llmapis.llm_api import LlmApiService
from Middleware.utilities import config_utils, file_utils, vector_db_utils
from Middleware.workflows.managers.workflow_manager import WorkflowManager
from Tests.integration.test_memory_maintenance import chunk_workflow


@pytest.mark.parametrize("profile", [
    "_example_project_manager_with_vector_memory",
    "_example_tabletop_game_master_with_file_memory",
])
@pytest.mark.parametrize("repeat", [False, True, "trim"])
def test_memory_examples_receive_each_completed_step_once(memory_example, monkeypatch, profile, repeat):
    """Check extraction input and saved results before and after the replies change."""
    monkeypatch.setattr(state, "USERS", [profile])
    batches = []

    def reply(provider, conversation, **kwargs):
        if provider._endpoint_name == "Responder-Endpoint":
            return "Acknowledged." if repeat == "trim" or (repeat and number <= 8) else f"Acknowledged update {number}."
        system = conversation[0]["content"]
        if "JSON array" in system or "scene note" in system:
            steps = re.findall(r"Step (\d+) has been completed", conversation[-1]["content"])
            batches.append([int(step) for step in steps])
            summary = f"Completed through stage {steps[-1]}."
            if "JSON array" in system:
                return json.dumps([dict(title="Task", summary=summary, entities=[], key_phrases=[])])
            return summary
        return f"Details of stage {number}."

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", reply)
    history = [dict(role="system", content="[DiscussionId]sample[/DiscussionId]")]
    for number in range(1, 14):
        step = f"Step {number} has been completed."
        if repeat == "trim":
            if number == 8:
                history = history[:1] + history[9:]
            if number % 2 == 0:
                step = "Proceed"
        history.append(dict(role="user", content=step))
        answer = handle_user_prompt(str(number), [item.copy() for item in history], stream=False)
        assert answer.startswith("Acknowledged")
        history.append(dict(role="assistant", content=answer))

    groups = [[n] if repeat == "trim" else [n, n + 1] for n in range(1, 13, 2)]
    assert batches == groups
    expected = [f"Completed through stage {group[-1]}." for group in groups]
    if "vector" in profile:
        rows = vector_db_utils.search_memories_by_keyword("sample", "Task")
        assert sorted(row["memory_text"] for row in rows) == sorted(expected)
    else:
        path = config_utils.get_discussion_memory_file_path("sample")
        assert [note for note, _ in file_utils.read_chunks_with_hashes(path)] == expected


@pytest.fixture
def append_group(chunk_workflow, tmp_path):
    """Record each child execution on disk and open a fresh manager for each request."""
    _, cursor, _, messages, _ = chunk_workflow
    effect = tmp_path / "effect.txt"
    (tmp_path / "group").write_text(json.dumps([
        dict(type="SaveCustomFile", filepath=str(effect), mode="append", content="{agent1Input}"),
    ]))

    def run(history):
        assert WorkflowManager("parent").run_workflow(history[:], "turn", discussionId="book") == "Reply"

    return run, cursor, messages[:3], effect


@pytest.mark.parametrize("result", ["", "Done.", "Value {turn}"])
def test_child_resumes_after_repeated_tool_results(append_group, result):
    """Resume a prior cursor, trim the head and edit unfinished input."""
    run, cursor, history, effect = append_group
    old = cursor.read_text()
    for turn in range(3, 8):
        history.append(dict(role="user", content="Pending"))
        run(history)
        history[-1]["content"] = f"event {turn}"
        history.extend([
            dict(role="assistant", content="Checking", tool_calls=[
                dict(function=dict(name="status", arguments=dict(item=turn)))]),
            dict(role="tool", content=result.format(turn=turn)),
        ])
        run(history)
        if turn == 5:
            history = history[-3:]
        if turn == 6:
            history = history[-1:]
        run(history)
    assert re.findall(r"event \d", effect.read_text()) == [f"event {i}" for i in range(3, 8)]
    assert "Pending" not in effect.read_text()
    bookmarks = cursor.read_text().splitlines()
    assert bookmarks[0] == old
    assert len(set(bookmarks)) == len(bookmarks) == 6


@pytest.mark.parametrize("completed", [1, 2])
def test_prior_content_bookmarks_do_not_skip_or_repeat_groups(append_group, completed):
    """A saved content hash covers one boundary even when later replies are identical."""
    run, cursor, history, effect = append_group
    old = [cursor.read_text()] + [hashlib.sha256(b"Recorded").hexdigest()] * completed
    cursor.write_text("\n".join(old))
    for turn in range(3):
        history.extend([
            dict(role="user", content=f"update {turn}"),
            dict(role="assistant", content="Checking"),
            dict(role="assistant", content="Recorded"),
        ])
    run(history)
    run(history)
    assert re.findall(r"update \d", effect.read_text()) == [f"update {i}" for i in range(completed, 3)]
    assert cursor.read_text().splitlines()[:len(old)] == old


def test_legacy_reply_matches_the_end_of_the_completed_group(append_group):
    run, cursor, history, effect = append_group
    done = dict(role="assistant", content="Done")
    cursor.write_text(cursor.read_text() + "\n" + hashlib.sha256(b"Done").hexdigest())
    history += [done, dict(role="user", content="Accepted"), done.copy()]
    history += [dict(role="user", content=word) for word in ("First", "Second", "Third")]
    run(history)
    run(history)
    assert re.findall(r"Accepted|First|Second|Third", effect.read_text()) == ["First", "Second", "Third"]


@pytest.mark.parametrize("resize", [False, True])
def test_complete_group_still_matches_after_head_trim_or_resize(append_group, tmp_path, resize):
    run, _, history, effect = append_group

    def group(n):
        return [dict(role="user", content=f"Step {n}"), dict(role="user", content="Proceed"),
                dict(role="assistant", content="Done")]

    run(history + group(1) + group(2) + group(3))
    if resize:
        path = tmp_path / "parent"
        config = json.loads(path.read_text())
        config[0]["chunkSize"] = 2
        path.write_text(json.dumps(config))
    retained = history + group(1) + group(2) + group(3) if resize else group(3)
    run(retained + group(4))
    run(retained + group(4) + group(5))
    assert re.findall(r"Step [0-9]", effect.read_text()) == [f"Step {i}" for i in range(1, 6)]


def test_partial_head_trim_keeps_the_surviving_boundary(append_group):
    run, _, history, effect = append_group

    def group(n):
        return [dict(role="user", content=f"Step {n}"), dict(role="user", content=f"Confirm {n}"),
                dict(role="assistant", content="Done")]

    run(history + group(1) + group(2))
    trimmed = group(2)[1:] + group(3)
    run(trimmed)
    run(trimmed + group(4))
    run(trimmed + group(4))
    assert re.findall("Confirm [0-9]|Done", effect.read_text()) == [
        "Confirm 1", "Done", "Confirm 2", "Done", "Confirm 3", "Done", "Confirm 4", "Done"]


@pytest.mark.parametrize("role", ["user", "assistant", "tool"])
def test_isolated_child_repeated_start_and_end_are_new_work(chunk_workflow, tmp_path, monkeypatch, role):
    run, cursor, memory, messages, _ = chunk_workflow
    (tmp_path / "group").write_text(json.dumps([dict(type="QualityMemory")]))
    sources = []

    def reply(provider, conversation, **kwargs):
        sources.extend(re.findall("Step [0-9]", conversation[-1]["content"]))
        return f"Saved phase {len(sources)}."

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", reply)
    messages[3:] = []
    for n in range(1, 5):
        messages.extend([dict(role=role, content="Done"), dict(role="user", content=f"Step {n}"),
                         dict(role=role, content="Done" if n == 1 else "Proceed")])
        run(len(messages))
    run(len(messages))
    assert sources == ["Step 1", "Step 2", "Step 3", "Step 4"]
    assert len(cursor.read_text().splitlines()) == len(file_utils.read_chunks_with_hashes(str(memory))) == 5


def test_repeated_child_prefix_resumes_only_its_own_vector_work(chunk_workflow, tmp_path, monkeypatch):
    run, cursor, _, messages, settings = chunk_workflow
    settings.update(useVectorForQualityMemory=True, vectorMemoryMaxMessagesBetweenChunks=3,
                    vectorMemoryChunkEstimatedTokenSize=6)
    (tmp_path / "group").write_text(json.dumps([dict(type="QualityMemory")]))
    messages[6] = messages[5].copy()
    messages[8] = messages[5].copy()
    prompts = []

    def reply(provider, conversation, **kwargs):
        prompts.append(re.findall("event [0-9]", conversation[-1]["content"]))
        if len(prompts) == 4:
            return "incomplete"
        return json.dumps([dict(title="Board", summary=f"Fact {len(prompts)}", entities=[], key_phrases=[])])

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", reply)
    run(6)
    run(9)
    assert len(cursor.read_text().splitlines()) == 2
    run(9)
    run(9)
    assert prompts == [["event 3"], ["event 4", "event 5"], ["event 5"],
                       ["event 7", "event 5"], ["event 7", "event 5"]]
    assert len(vector_db_utils.search_memories_by_keyword("book", "Board")) == 4
    assert len(cursor.read_text().splitlines()) == 3


@pytest.mark.parametrize("vector", [False, True])
@pytest.mark.parametrize("role", ["user", "assistant"])
def test_trimmed_child_ignores_older_bookmarks(chunk_workflow, tmp_path, monkeypatch, vector, role):
    """A repeated interior message cannot skip new work. A saved vector prefix still counts."""
    run, cursor, memory, messages, settings = chunk_workflow
    settings.update(useVectorForQualityMemory=vector, vectorMemoryMaxMessagesBetweenChunks=3,
                    vectorMemoryChunkEstimatedTokenSize=6, chunkEstimatedTokenSize=6)
    (tmp_path / "group").write_text(json.dumps([dict(type="QualityMemory")]))
    messages[5]["role"] = role
    prompts = []

    def reply(provider, conversation, **kwargs):
        prompts.append(re.findall("event [0-9]", conversation[-1]["content"]))
        summary = f"Fact {len(prompts)}"
        if not vector:
            return summary
        if len(prompts) == 4:
            return "incomplete"
        return json.dumps([dict(title="Board", summary=summary, entities=[], key_phrases=[])])

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", reply)
    run(6)
    prior = cursor.read_text()
    messages[:] = [messages[5], messages[6], messages[3], messages[8]]
    run(4)
    expected = [["event 3"], ["event 4", "event 5"], ["event 6"], ["event 3", "event 8"]]
    assert prompts == expected
    if vector:
        assert cursor.read_text() == prior
        run(4)
        expected.append(["event 3", "event 8"])
    run(4)
    assert prompts == expected
    assert len(cursor.read_text().splitlines()) == 3
    if vector:
        facts = vector_db_utils.search_memories_by_keyword("book", "Board")
        assert sorted(row["memory_text"] for row in facts) == ["Fact 1", "Fact 2", "Fact 3", "Fact 5"]
    else:
        assert [text for text, _ in file_utils.read_chunks_with_hashes(str(memory))] == [
            "Earlier note", "Fact 1", "Fact 2", "Fact 3", "Fact 4"]


@pytest.mark.parametrize("same_request", [False, True])
def test_child_memory_distinguishes_replies_in_separate_groups(chunk_workflow, tmp_path, monkeypatch, same_request):
    """Each isolated child sees just one acknowledgment and must save its own update."""
    run, _, memory, messages, _ = chunk_workflow
    (tmp_path / "group").write_text(json.dumps([dict(type="QualityMemory")]))
    for i in (5, 8):
        if same_request:
            messages[i - 1] = dict(role="user", content="Proceed")
        messages[i] = dict(role="assistant", content="Acknowledged.")
    sources = []

    def reply(provider, conversation, **kwargs):
        sources.append(conversation[-1]["content"])
        return f"Saved phase {len(sources)}."

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", reply)
    run(6)
    run(9)
    run(9)
    assert len(sources) == 2
    assert "event 3" in sources[0] and "event 6" in sources[1]
    assert [text for text, _ in file_utils.read_chunks_with_hashes(str(memory))] == [
        "Earlier note", "Saved phase 1.", "Saved phase 2."]
