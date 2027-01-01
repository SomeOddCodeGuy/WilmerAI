"""Exercise the shipped project workflow with a local stand-in for the chat provider."""

import json

import pytest

from Middleware.api.workflow_gateway import handle_user_prompt
from Middleware.common import instance_global_variables as state
from Middleware.llmapis.llm_api import LlmApiService


@pytest.fixture
def project(memory_example, monkeypatch):
    """Select the shipped project manager profile."""
    monkeypatch.setattr(state, "USERS", ["_example_project_manager_with_vector_memory"])


def test_project_search_preserves_reason_after_milestone_changes(project, monkeypatch, caplog):
    """Keep searchable reasons separate from revised status and unrelated discussions."""
    calls = []

    def respond(provider, conversation, **kwargs):
        """Read rendered chat messages and simulate the selected role.

        Args:
            provider (LlmApiService): Configured endpoint and stream mode.
            conversation (list): Messages sent by dispatch.
            **kwargs: Remaining provider options.

        Returns:
            str or generator: Buffered text or provider chunks.
        """
        system = conversation[0]["content"]
        message = conversation[-1]["content"]
        calls.append((system, message))
        assert not kwargs.get("tools")
        assert "[DiscussionId]" not in str(conversation)
        if provider._endpoint_name == "Memory-Generation-Endpoint":
            assert not provider.stream
            if "JSON array" in system:
                assert "unrelated" in system
                if "offline deployments" in message:
                    summary = "SQLite supports offline deployments. Pilot due January 1."
                else:
                    assert "packaging" in message and "January 8" in message
                    summary = "Packaging delay moved the pilot to January 8."
                return json.dumps([dict(title="Pilot", summary=summary, entities=[], key_phrases=[])])
            assert "project brief" in system
            assert "Pilot due January 1" in message
            return "Pilot due January 8" if "Packaging delay" in message else "Pilot due January 1"

        assert provider._endpoint_name == "Responder-Endpoint"
        assert "No state document has been created yet" not in system
        assert "No relevant memories found" not in system
        assert "VectorMemorySearch" not in system
        if provider.stream:
            return (dict(token=part, finish_reason=end) for part, end in [("Brief", None), (" ready", "stop")])
        return "Received update " + str(len(calls))

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", respond)
    tag = dict(role="system", content="[DiscussionId]pilot[/DiscussionId]")
    history = [tag]
    for update in (
        "We chose SQLite for offline deployments.",
        "Pilot due January 1.",
        "Move the pilot to January 8 because of packaging.",
        "What is a good soup recipe?",
        "Who owns testing?",
    ):
        history.append(dict(role="user", content=update))
        reply = handle_user_prompt(str(len(history)), [item.copy() for item in history], stream=False)
        assert reply.startswith("Received update")
        history.append(dict(role="assistant", content=reply))

    assert len(calls) == 9
    assert "soup" in calls[-3][1]
    assert "Redirect unrelated" in calls[-4][0] and "soup" in calls[-4][1]
    question = dict(role="user", content="When is the milestone and why SQLite?")
    stream = handle_user_prompt("brief", [tag.copy(), question.copy()], stream=True)
    frames = [chunk.strip() for chunk in stream]
    assert frames[-1] == "data: [DONE]"
    choices = [json.loads(frame.removeprefix("data: "))["choices"][0] for frame in frames[:-1]]
    assert choices[-1]["finish_reason"] == "stop"
    assert "".join(choice["delta"].get("content") or "" for choice in choices) == "Brief ready"
    assert len(calls) == 10
    system, latest = calls[-1]
    assert f'<message role="user" speaker="User">{question["content"]}</message>' in latest
    assert latest.endswith("<next_speaker>Assistant</next_speaker>")
    assert "No saved project records" not in system
    _, records = system.split("<current_brief>")
    status, remainder = records.split("</current_brief>")
    _, notes = remainder.split("<historical_notes>")
    evidence, _ = notes.split("</historical_notes>")
    assert "Pilot due January 8" in status and "January 1" not in status
    assert "offline deployments" in evidence and "offline deployments" not in status

    for prefix in ([], [dict(role="system", content="[DiscussionId]garden[/DiscussionId]")]):
        assert handle_user_prompt("separate", prefix + [question.copy()], stream=False)
        assert "No saved project records" in calls[-1][0]
        assert "<current_brief>" not in calls[-1][0]
        assert "<historical_notes>" not in calls[-1][0]
        assert "offline deployments" not in calls[-1][0]
        assert "January 8" not in calls[-1][0]
    assert "no such table" not in caplog.text


@pytest.mark.parametrize("first_review, finish_reason", [
    pytest.param("", "stop", id="incomplete"),
    pytest.param("[]", "stop", id="no-changes"),
    pytest.param('\n[{"title":"Storage","summary":"SQLite requires a server.","entities":[],"key_phrases":[]}]\n',
                 "length", id="capped"),
])
def test_project_retries_extraction_and_finds_facts_without_a_brief(
        project, monkeypatch, caplog, first_review, finish_reason):
    """Retry unrecorded history and retrieve the indexed update after an empty merge.

    Args:
        first_review (str): Extraction result before the team announces a decision.
        finish_reason (str): Provider status for the first buffered child workflow.
    """
    extractions = []
    merges = []
    prompts = []

    def respond(provider, conversation, **kwargs):
        """Skip the first chunk, then index a decision without producing a brief.

        Args:
            provider (LlmApiService): Selected endpoint.
            conversation (list): Rendered messages for the selected role.
            **kwargs: Remaining provider options.

        Returns:
            str: Buffered extraction, empty merge or reply.
        """
        system = conversation[0]["content"]
        if provider._endpoint_name == "Responder-Endpoint":
            prompts.append(system)
            return "Acknowledged."
        assert provider._endpoint_name == "Memory-Generation-Endpoint"
        message = conversation[-1]["content"]
        if "JSON array" in system:
            extractions.append(message)
            if len(extractions) == 1:
                return provider._api_handler._parse_non_stream_response({
                    "choices": [{"message": {"content": first_review}, "finish_reason": finish_reason}]
                })
            return json.dumps([dict(title="Storage", summary="SQLite works offline.", entities=[], key_phrases=[])])
        merges.append((system, message))
        return ""

    monkeypatch.setattr(LlmApiService, "get_response_from_llm", respond)
    history = [dict(role="system", content="[DiscussionId]storage[/DiscussionId]")]
    for question in ("Hello.", "Any news?", "We chose SQLite for offline use.", "Why SQLite?", "Explain SQLite."):
        history.append(dict(role="user", content=question))
        reply = handle_user_prompt("storage", [item.copy() for item in history], stream=False)
        assert reply == "Acknowledged."
        history.append(dict(role="assistant", content=reply))

    assert len(merges) == 1
    assert "project brief" in merges[0][0] and "SQLite works offline." in merges[0][1]
    assert len(extractions) == 2
    assert "SQLite" not in extractions[0]
    assert "Hello." in extractions[1] and "We chose SQLite" in extractions[1]
    assert "<historical_notes>" not in prompts[2]
    for prompt in prompts[-2:]:
        assert "<current_brief>" not in prompt
        assert "No saved project records" not in prompt
        _, notes = prompt.split("<historical_notes>")
        evidence, _ = notes.split("</historical_notes>")
        assert "SQLite works offline." in evidence
        assert "requires a server" not in evidence
    assert "no such table" not in caplog.text
