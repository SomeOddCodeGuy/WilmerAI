"""Caption reuse across independent requests in one discussion."""

from unittest.mock import Mock
from xml.etree import ElementTree

import pytest
from cryptography.fernet import Fernet

from Middleware.api.workflow_gateway import collapse_duplicate_tool_calls
from Middleware.models.conversation_message import DerivedContextMessage, ToolResultMessage
from Middleware.models.generated_text import CappedText
from Middleware.services.prompt_history_service import history_variables
from Middleware.utilities.hashing_utils import hash_message_with_images
from Middleware.workflows.handlers.impl import specialized_node_handler as nodes
from Middleware.workflows.models.execution_context import ExecutionContext


@pytest.fixture
def discussion(memory_example, tmp_path, mocker):
    key = Fernet.generate_key()
    path = tmp_path / "Public/DiscussionIds/1234567890abcdef/discussion/vision_responses.json"
    dispatch = mocker.patch.object(nodes.LLMDispatchService, "dispatch", return_value="A blue clock.")
    mocker.patch.object(nodes, "LockingService")
    mocker.patch.object(nodes.cancellation_service, "is_cancelled", return_value=False)
    variables = Mock()
    variables.apply_variables.side_effect = lambda prompt, context: prompt

    def process(messages, owner="1234567890abcdef"):
        context = ExecutionContext(
            request_id="request", workflow_id="workflow", discussion_id="discussion", stream=False,
            messages=messages, api_key_hash=owner, encryption_key=key,
            config=dict(saveVisionResponsesToDiscussionId=True, addAsUserMessage=True, message="[IMAGE_BLOCK]"))
        node = nodes.SpecializedNodeHandler(workflow_manager=Mock(), workflow_variable_service=variables)
        return node.handle_image_processor_node(context)

    return process, path, key, dispatch


def test_text_only_lookup_leaves_missing_and_unreadable_caches_untouched(discussion):
    process, path, key, dispatch = discussion
    source = {"role": "user", "content": "Show the dial."}
    assert process([source]) == "There were no images attached to the message"
    assert not path.parent.exists()
    assert process([dict(source, images=["clock-image"])]) == "A blue clock."
    original = path.read_bytes()
    assert b"blue clock" not in original
    assert "clock" not in process([source], owner="fedcba0987654321")
    path.write_bytes(b"invalid")
    assert "clock" not in process([source])
    assert path.read_bytes() == b"invalid"
    path.write_bytes(original)
    assert process([source]) == "A blue clock."
    assert path.read_bytes() == original
    dispatch.assert_called_once()


def test_caption_requires_a_unique_matching_source_and_predecessor(discussion):
    process, path, key, dispatch = discussion
    previous = {"role": "assistant", "content": "Show the dial."}
    source = {"role": "user", "content": ""}
    attached = dict(source, images=["clock-image"])
    assert process([previous, attached]) == "A blue clock."
    original = path.read_bytes()
    for messages in (
        [previous, source, previous, source],
        [dict(previous, content="Show the date."), source],
        [previous, dict(source, content="Edited")],
        [previous, dict(source, role="assistant")],
    ):
        before = messages.copy()
        assert "clock" not in process(messages)
        assert messages == before

    messages = [previous, source, {"role": "assistant", "content": "Another view?"}, source]
    assert process(messages) == "A blue clock."
    assert isinstance(messages[2], DerivedContextMessage)
    assert messages[2] == {"role": "user", "content": "A blue clock."}
    assert len(messages) == 5
    assert path.read_bytes() == original
    saved = nodes.read_vision_responses(str(path), key)
    assert all(marker not in str(saved) for marker in ("Show the dial.", "clock-image"))
    saved[hash_message_with_images(attached)] = "Different caption"
    nodes.write_vision_responses(str(path), saved, key)
    messages = [previous, source]
    assert "Different caption" not in process(messages)
    assert messages == [previous, source]
    dispatch.assert_called_once()


@pytest.mark.parametrize("replacement", ["A red clock.", CappedText("A red")])
def test_replacing_an_image_never_recalls_the_old_description(discussion, replacement):
    process, path, key, dispatch = discussion
    source = {"role": "user", "content": "Describe the clock."}
    original = dict(source, images=["blue"])
    assert process([original]) == "A blue clock."
    dispatch.return_value = replacement
    assert process([dict(source, images=["red"])]) == replacement
    messages = [source]
    output = process(messages)
    saved = nodes.read_vision_responses(str(path), key)
    if isinstance(replacement, CappedText):
        assert "clock" not in output and messages == [source]
        assert replacement not in saved.values()
    else:
        assert output == replacement and messages[1]["content"] == replacement
    assert saved[hash_message_with_images(original)] == "A blue clock."
    assert dispatch.call_count == 2


def test_replacement_with_same_legacy_key_retries_only_the_new_group(discussion):
    process, path, key, dispatch = discussion
    source = {"role": "user", "content": "Compare."}
    original = dict(source, images=["ab", "c"])
    changed = dict(source, images=["a", "bc"])
    assert hash_message_with_images(original) == hash_message_with_images(changed)
    dispatch.side_effect = ["first", "second", "third", CappedText("fou"), "third", "fourth", "single"]
    assert process([original]) == "first\n-------------\nsecond"
    assert process([changed]) == "third\n-------------\nfou"
    assert "first" not in process([source])
    assert process([changed]) == "third\n-------------\nfourth"
    assert process([source]) == "third\n-------------\nfourth"
    assert process([dict(source, images=["abc"])]) == "single"
    assert process([source]) == "single"
    assert process([original]) == "first\n-------------\nsecond"
    assert dispatch.call_count == 7


def test_conflicting_duplicate_source_cannot_revive_an_earlier_caption(discussion):
    process, _, _, dispatch = discussion
    prior = {"role": "assistant", "content": "Show me."}
    source = {"role": "user", "content": "Here."}
    assert process([prior, dict(source, images=["blue"])]) == "A blue clock."
    dispatch.return_value = "A red clock."
    assert process([prior, source, prior, dict(source, images=["red"])]) == "A red clock."
    assert "clock" not in process([prior, source])
    assert dispatch.call_count == 2


def _call(call_id, item, name="view"):
    return {"id": call_id, "function": {"name": name, "arguments": {"item": item}}}


def _exchange(calls, *results):
    return [
        {"role": "user", "content": "Check the diagram."},
        {"role": "assistant", "content": "", "tool_calls": calls},
        *results,
    ]


def _tool_xml(messages):
    variables = history_variables(messages, {"serializeConversation": True}, include_sysmes=True,
                                  multiplier=1, window_budget=None)
    return ElementTree.fromstring(f"<results>{variables['tool_call_results']}</results>")


@pytest.mark.parametrize("call_id,item,name", [
    ("call-b", "chart-b", "view"),
    ("call-a", "chart-b", "view"),
    ("call-b", "chart-a", "view"),
    ("call-a", "chart-a", "preview"),
])
def test_changed_tool_call_does_not_inherit_the_original_caption(discussion, call_id, item, name):
    process, path, key, dispatch = discussion
    result = {"role": "tool", "content": "OK", "tool_call_id": "call-a"}
    initial = _call("call-a", "chart-a")
    process(_exchange([initial], dict(result, images=["blue"])))
    saved = path.read_bytes()
    assert "chart-a" not in str(nodes.read_vision_responses(str(path), key))

    changed = _exchange([_call(call_id, item, name)], dict(result, tool_call_id=call_id))
    process(changed)
    record = _tool_xml(changed).find("result")
    assert record.get("call_id") == call_id and record.findtext("output") == "OK"
    assert record.find("attached_image_description") is None

    unchanged = _exchange([initial], result)
    process(unchanged)
    assert _tool_xml(unchanged).findtext("result/attached_image_description") == "A blue clock."
    assert path.read_bytes() == saved
    dispatch.assert_called_once()


def test_parallel_results_match_their_own_calls_and_ignore_ambiguous_ids(discussion):
    process, _, _, dispatch = discussion
    calls = [_call("a", "first"), _call("b", "second")]
    first = {"role": "tool", "content": "OK", "tool_call_id": "a"}
    second = dict(first, tool_call_id="b")
    process(_exchange(calls, first, dict(second, images=["blue"])))

    for group in (calls, [calls[0], _call("b", "replacement")], [calls[0], calls[1], calls[1]]):
        messages = _exchange(group, first, second)
        process(messages)
        records = _tool_xml(messages)
        assert records[0].find("attached_image_description") is None
        if group == calls:
            assert records[1].findtext("attached_image_description") == "A blue clock."
        else:
            assert records.find(".//attached_image_description") is None
    dispatch.assert_called_once()


def test_idless_result_needs_a_unique_matching_named_call(discussion):
    process, _, _, dispatch = discussion
    call = _call(None, "first")
    result = ToolResultMessage({"role": "tool", "content": "OK"}, tool_name="view")
    image = ToolResultMessage(dict(result, images=["blue"]), tool_name="view")
    process(_exchange([call], image))
    assert process(_exchange([call], result)) == "A blue clock."
    for calls in ([], [_call(None, "other")], [call, _call(None, "second")]):
        messages = _exchange(calls, result)
        process(messages)
        assert len(messages) == 3
    dispatch.assert_called_once()


def test_tool_caption_needs_consistent_call_and_result_metadata(discussion):
    process, _, _, dispatch = discussion
    calls = [_call("a", "first")]
    result = {"role": "tool", "content": "OK", "tool_call_id": "a"}
    process(_exchange(calls, dict(result, images=["blue"])))

    for messages in (
        _exchange(calls, ToolResultMessage(result, is_error=True)),
        _exchange(calls, ToolResultMessage(result, tool_name="other")),
        _exchange([{"id": "a", "function": {"name": "view"}}], result),
        _exchange(calls, {"role": "user", "content": "New request."}, result),
    ):
        process(messages)
        assert _tool_xml(messages).find(".//attached_image_description") is None

    assert process(_exchange(calls, result)) == "A blue clock."
    dispatch.assert_called_once()


def test_reused_id_in_one_turn_does_not_attach_a_caption_to_an_unmatched_result(discussion):
    process, _, _, dispatch = discussion
    calls = [_call("shared", "second")]
    result = {"role": "tool", "content": "OK", "tool_call_id": "shared"}
    process(_exchange(calls, dict(result, images=["blue"])))
    prior = _exchange([_call("shared", "first")], result)

    messages = prior + _exchange(calls, result)[1:]
    process(messages)
    unmatched = _tool_xml(messages).find("result[@status='unmatched']")
    assert unmatched is not None and unmatched.find("attached_image_description") is None

    messages = prior + _exchange(calls, result)
    process(messages)
    assert _tool_xml(messages).findtext("result/attached_image_description") == "A blue clock."
    dispatch.assert_called_once()


@pytest.mark.parametrize("call_id", [None, "first"])
def test_same_tool_on_an_edited_request_cannot_reuse_an_earlier_screenshot(discussion, call_id):
    process, path, key, dispatch = discussion
    calls = [{"id": call_id, "function": {"name": "screenshot", "arguments": {}}}]
    result = {"role": "tool", "name": "screenshot", "content": "OK", "tool_call_id": call_id}
    process(_exchange(calls, dict(result, images=["blue"])))
    saved = path.read_bytes()
    assert "Check the diagram." not in str(nodes.read_vision_responses(str(path), key))

    edited = _exchange(calls, result)
    edited[0]["content"] = "Check the map."
    process(edited)
    record = _tool_xml(edited).find("result")
    assert record.findtext("output") == "OK"
    assert record.find("attached_image_description") is None

    original = _exchange(calls, result)
    process(original)
    assert _tool_xml(original).findtext("result/attached_image_description") == "A blue clock."
    assert path.read_bytes() == saved
    dispatch.assert_called_once()


def test_mixed_tool_errors_prevent_reuse_of_a_success_caption(discussion):
    process, _, _, dispatch = discussion
    messages = [{"role": "user", "content": "Check the diagram."}]
    for call_id in ("a", "b", "c"):
        result = {"role": "tool", "tool_call_id": call_id, "content": "OK"}
        messages.extend(_exchange([_call(call_id, "chart")], result)[1:])
    messages[2]["images"] = ["blue"]
    process(collapse_duplicate_tool_calls(messages))
    del messages[2]["images"]
    assert process(collapse_duplicate_tool_calls(messages)) == "A blue clock."

    messages[-1] = ToolResultMessage(messages[-1], is_error=True)
    mixed = collapse_duplicate_tool_calls(messages)
    process(mixed)
    record = _tool_xml(mixed).find("result")
    assert record.find("output").get("status") == "mixed_error_reports"
    assert record.find("attached_image_description") is None
    dispatch.assert_called_once()


def test_idless_caption_cannot_cross_an_intervening_system_message(discussion):
    process, _, _, dispatch = discussion
    calls = [_call(None, "chart")]
    result = {"role": "tool", "name": "view", "content": "OK"}
    process(_exchange(calls, dict(result, images=["blue"])))
    interrupted = _exchange(calls, {"role": "system", "content": "Next task."}, result)
    process(interrupted)
    record = _tool_xml(interrupted).find("result[@status='unmatched']")
    assert record is not None and record.find("attached_image_description") is None
    assert process(_exchange(calls, result)) == "A blue clock."
    dispatch.assert_called_once()


@pytest.mark.parametrize("call_id", ["reused", None])
def test_tool_caption_follows_request_image_replacement_and_recovery(discussion, call_id):
    process, path, key, dispatch = discussion
    dispatch.side_effect = ["Clock input.", "Clock output.", "Map input.", "Map output."]

    def request(image=None, output=None):
        result = {"role": "tool", "name": "render", "content": "OK", "tool_call_id": call_id}
        messages = _exchange([_call(call_id, "diagram", "render")], result)
        if image:
            messages[0]["images"] = [image]
        if output:
            result["images"] = [output]
        descriptions = process(messages)
        record = _tool_xml(messages).find("result")
        assert record.findtext("output") == "OK"
        return descriptions, record.findtext("attached_image_description")

    clock = ("Clock input.\n-------------\nClock output.", "Clock output.")
    updated = ("Map input.\n-------------\nMap output.", "Map output.")
    assert request("clock-source", "clock-render") == clock
    original = path.read_bytes()
    assert request("clock-source") == clock
    assert request(output="clock-render") == clock
    assert request() == clock
    assert path.read_bytes() == original
    assert request("map-source") == ("Map input.", None)
    assert request() == ("Map input.", None)
    assert request("map-source", "map-render") == updated
    assert request() == updated
    saved = str(nodes.read_vision_responses(str(path), key))
    assert "map-source" not in saved and "map-render" not in saved
    assert dispatch.call_count == 4


@pytest.mark.parametrize("replacement", ["Map input.", CappedText("Map")])
def test_request_image_can_change_before_tool_history_returns(discussion, replacement):
    process, _, _, dispatch = discussion
    dispatch.side_effect = ["Clock input.", "Clock output.", replacement]
    call = _call("render", "diagram")
    result = {"role": "tool", "tool_call_id": "render", "content": "OK"}
    original = _exchange([call], dict(result, images=["clock-render"]))
    original[0]["images"] = ["clock-source"]
    process(original)
    assert _tool_xml(original).findtext("result/attached_image_description") == "Clock output."

    assert process([dict(original[0], images=["map-source"])]) == replacement
    later = _exchange([call], result)
    assert "Clock" not in process(later)
    record = _tool_xml(later).find("result")
    assert record.findtext("output") == "OK"
    assert record.find("attached_image_description") is None
    assert dispatch.call_count == 3


def test_new_tool_image_cannot_bind_to_an_unverified_request(discussion):
    process, _, _, dispatch = discussion
    dispatch.side_effect = ["Clock input.", "Clock output.", CappedText("Map"), "Map output."]
    call = _call("render", "diagram")
    result = {"role": "tool", "tool_call_id": "render", "content": "OK"}
    original = _exchange([call], dict(result, images=["clock-render"]))
    original[0]["images"] = ["clock-source"]
    process(original)
    process([dict(original[0], images=["map-source"])])
    changed = _exchange([call], dict(result, images=["map-render"]))
    process(changed)
    assert _tool_xml(changed).findtext("result/attached_image_description") == "Map output."

    restored = _exchange([call], result)
    restored[0]["images"] = ["clock-source"]
    assert process(restored) == "Clock input."
    assert _tool_xml(restored).find("result/attached_image_description") is None
    assert dispatch.call_count == 4
