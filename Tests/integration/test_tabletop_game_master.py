"""Exercise campaign continuity and the explicit d20 branch through the workflow gateway."""

import json
import sys
from xml.etree import ElementTree

import pytest

from Middleware.api.workflow_gateway import handle_user_prompt
from Middleware.common import instance_global_variables as state
from Middleware.llmapis.llm_api import LlmApiService


@pytest.fixture
def campaign(memory_example, monkeypatch):
    """Select the shipped campaign with isolated discussion and lock storage."""
    monkeypatch.setattr(state, "USERS", ["_example_tabletop_game_master_with_file_memory"])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "dont_write_bytecode", True)


def test_campaign_recap_survives_missing_world_notes(campaign, mocker):
    """Use saved events after the opening notes disappear and isolate other campaigns."""
    roll = mocker.patch("random.randint", return_value=16)
    prompts = []

    def respond(provider, conversation, **kwargs):
        """Simulate scene notes, a rolling recap and short narrative turns.

        Args:
            provider (LlmApiService): Selected endpoint and stream mode.
            conversation (list): Messages rendered by the workflow.
            **kwargs: Remaining provider options.

        Returns:
            str or generator: Buffered text or provider chunks.
        """
        assert not kwargs.get("tools")
        assert "[DiscussionId]" not in str(conversation)
        system = conversation[0]["content"]
        latest = conversation[-1]["content"]
        prompts.append(system)
        if provider._endpoint_name == "Memory-Generation-Endpoint":
            assert not provider.stream
            if "scene note" in system:
                assert "fictional events only" in system
                if "inspect the door" in latest:
                    assert "soup recipe" in latest and "recover the brass key" not in latest
                    return "The door leads to the bell tower."
                assert "flooded keep" in latest and "recover the brass key" in latest
                return "The party crossed the flooded keep and secured the brass key."
            previous, scenes = latest.split("<new_scenes>")
            if "bell tower" in scenes:
                assert "holds the brass key" in previous
                return "The party holds the brass key outside the bell tower."
            assert "secured the brass key" in scenes
            return "The party holds the brass key at the keep."

        assert provider._endpoint_name == "Responder-Endpoint"
        assert "There is not yet a summary file" not in system
        assert latest.endswith("<next_speaker>Assistant</next_speaker>")
        transcript = latest[latest.index("<conversation>"):latest.index("</conversation>") + len("</conversation>")]
        turns = ElementTree.fromstring(transcript).findall("message")
        assert 1 <= len(turns) <= 5
        assert turns[-1].get("role") == "user"
        latest = turns[-1].text
        if provider.stream:
            assert "<turn_check>d20 16 (success)</turn_check>" in system
            return (dict(token=text, finish_reason=end) for text, end in [
                ("d20 16. You cross ", None), ("and recover the brass key.", "stop")
            ])
        assert "<turn_check>No roll</turn_check>" in system
        if "guard" in latest:
            assert "flooded keep" in system and "missing brass key" in system
            return "The guard points to a slippery beam across the flooded keep."
        if "inspect" in latest:
            return "The door leads to the bell tower."
        if "soup recipe" in latest:
            assert "steer unrelated questions" in system
            return "Back at the door, what do you do?"
        if "Where am I?" in latest and "holds the brass key" not in system:
            assert "invent a small original setting" in system and "keep" not in system
            return "A lantern ferry is leaving the cloud market."
        return "What do you do next?"

    mocker.patch.object(LlmApiService, "get_response_from_llm", respond)
    tag = "[DiscussionId]keep[/DiscussionId]"
    world = dict(role="system", content=tag + " A flooded keep. Find the missing brass key.")
    history = [dict(role="user", content="I ask the guard for directions.")]
    opening = handle_user_prompt("guard", [world, *history], stream=False)
    roll.assert_not_called()
    history.extend([dict(role="assistant", content=opening), dict(role="user", content=" /ROLL I cross the beam.")])
    frames = list(handle_user_prompt("beam", [dict(role="system", content=tag), *history], stream=True))
    assert frames[-1].strip() == "data: [DONE]"
    choices = [json.loads(frame.removeprefix("data: "))["choices"][0] for frame in frames[:-1]]
    assert choices[-1]["finish_reason"] == "stop"
    crossing = "".join(choice["delta"].get("content") or "" for choice in choices)
    history.extend([dict(role="assistant", content=crossing), dict(role="user", content="I inspect the door.")])
    for follow_up in ("Suggest a soup recipe.", "I listen at the door."):
        reply = handle_user_prompt("door", [dict(role="system", content=tag), *history], stream=False)
        assert "holds the brass key" in prompts[-1]
        history.extend([dict(role="assistant", content=reply), dict(role="user", content=follow_up)])
    assert handle_user_prompt("listen", [dict(role="system", content=tag), *history], stream=False)
    assert len(prompts) == 9
    assert "holds the brass key outside the bell tower" in prompts[-1]

    for setting in (tag, "[DiscussionId]valley[/DiscussionId]", ""):
        messages = [dict(role="system", content=setting), dict(role="user", content="Where am I?")]
        opening = handle_user_prompt("location", messages, stream=False)
        assert ("holds the brass key" in prompts[-1]) == (setting == tag)
        assert ("cloud market" in opening) == (setting != tag)
    assert len(prompts) == 12
    roll.assert_called_once_with(1, 20)


def test_only_an_explicit_new_action_rolls_again(campaign, mocker):
    """Roll on each explicit player request, including regeneration, and ignore other text."""
    roll = mocker.patch("random.randint", side_effect=[10, 11])
    provider = mocker.patch.object(LlmApiService, "get_response_from_llm", return_value="The rope swings.")
    for role, action, expected in [
        ("user", "/roll I jump", "d20 10 (setback)"),
        ("user", "/roll I jump", "d20 11 (success)"),
        ("user", "/roll", "No roll"),
        ("user", 'The sign says "/roll I jump"', "No roll"),
        ("user", "/roller", "No roll"),
        ("assistant", "/roll I jump", "No roll"),
    ]:
        assert handle_user_prompt("rope", [dict(role=role, content=action)], stream=False)
        system = provider.call_args.kwargs["conversation"][0]["content"]
        assert f"<turn_check>{expected}</turn_check>" in system
    assert roll.call_count == 2
