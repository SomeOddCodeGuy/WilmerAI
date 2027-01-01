"""Offline regression checks for authored XML prompts and tool-result history."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from Middleware.api.workflow_gateway import collapse_duplicate_tool_calls
from Middleware.models.conversation_message import DerivedContextMessage, ToolResultMessage, bookmark_content
from Middleware.services.prompt_history_service import history_variables
from Middleware.utilities.text_utils import replace_brackets_in_list, rough_estimate_token_length
from Middleware.workflows.handlers.impl import specialized_node_handler as image_nodes
from Middleware.workflows.managers import workflow_variable_manager as variables
from Middleware.workflows.models.execution_context import ExecutionContext


def render(messages, *, window=None, include_sysmes=True, **overrides):
    config = dict(serializeConversation=True, toolHistoryMode="variables")
    config.update(overrides)
    values = history_variables(messages, config, window_budget=window, multiplier=1, include_sysmes=include_sysmes)
    return values["chat_user_prompt_conversation"], values["tool_call_results"]


def exchange(call_id, output, name="ReadCase"):
    return [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": call_id, "function": {"name": name, "arguments": '{"a": "one & two"}'}}]},
        {"role": "tool", "tool_call_id": call_id, "content": output},
    ]


def test_xml_escapes_content_and_keeps_prior_speaker_when_selection_trims_it():
    messages = [
        {"role": "system", "content": "separate instructions"},
        {"role": "assistant", "name": "A&B", "content": "old answer"},
        {"role": "user", "name": 'R"<>', "content": "User: A < B & C"},
        {"role": "assistant", "content": "Sage:"},
    ]
    before = deepcopy(messages)
    text, results = render(messages, minMessagesInVariable=0, maxEstimatedTokensInVariable=0)
    assert text == (
        '<conversation>\n  <message role="user" speaker="R&quot;&lt;&gt;">User: A &lt; B &amp; C</message>\n'
        '</conversation>\n\n<next_speaker>A&amp;B</next_speaker>\nSage:'
    )
    assert messages == before
    assert results == ""


def test_xml_preserves_newlines_and_exposes_invalid_characters_as_text():
    messages = [
        {"role": "assistant", "name": "Guide\x01", "content": "Ready."},
        {"role": "user", "name": "Guest\ufffe", "content": "Line\tone\nLine\x00two"},
        *exchange("id\ud800", "\x1b[31mred\x1b[0m\n<&>", "Read\x03"),
    ]
    messages[2]["tool_calls"][0]["function"]["arguments"] = "item\x0b"
    messages[-1]["tool_name"] = "Other\x04"
    before = deepcopy(messages)
    text, result = render(messages)
    history = ElementTree.fromstring(f"<history>{text}</history>")
    user = history.find("conversation/message[@role='user']")
    assert user.get("speaker") == r"Guest\ufffe"
    assert user.text == "Line\tone\nLine\\u0000two"
    assert history.findtext("next_speaker") == r"Guide\u0001"
    assert r"Read\u0003" in history.find("conversation")[-1].text
    evidence = ElementTree.fromstring(result)
    assert evidence.get("call_id") == r"id\ud800"
    assert evidence.get("tool") == r"Read\u0003"
    assert evidence.findtext("arguments") == r"item\u000b"
    assert evidence.find("output").get("reported_tool") == r"Other\u0004"
    assert evidence.findtext("output") == "\\u001b[31mred\\u001b[0m\n<&>"
    assert messages == before


def test_trailing_adapter_prefixed_cue_does_not_become_a_dialogue_row():
    text, _ = render([
        {"role": "assistant", "name": "Guide", "content": "Assistant: Hello."},
        {"role": "user", "content": "User: Continue."},
        {"role": "assistant", "content": "Assistant: Sage:"},
    ])
    assert text.count("<message ") == 2
    assert "Assistant: Hello." in text and "User: Continue." in text
    assert text.endswith("<next_speaker>Guide</next_speaker>\nSage:")


def test_mixed_system_rows_follow_endpoint_split_and_skip_empty_assistants():
    messages = [
        {"role": "system", "content": "leading"},
        {"role": "user", "content": [{"text": "first"}, {"text": "second"}]},
        {"role": "system", "content": "later"},
        {"role": "assistant", "name": "unused", "content": ""},
    ]
    chat, _ = render(messages)
    completion, _ = render(messages, include_sysmes=False)
    assert 'role="system" speaker="System">later' in chat
    assert 'later' not in completion
    for text in (chat, completion):
        assert "first\nsecond" in text
        assert "leading" not in text
        assert text.endswith("<next_speaker>Assistant</next_speaker>")
        assert 'role="assistant"' not in text


def test_count_reserves_request_and_xml_overhead_consumes_dialogue_budget():
    messages = [
        {"role": "assistant", "content": "&" * 40},
        {"role": "user", "content": "latest"},
        {"role": "assistant", "content": "post one"},
        {"role": "assistant", "content": "post two"},
    ]
    text, _ = render(messages, maxMessagesInConversation=2)
    assert text.count("<message ") == 2
    assert "latest" in text and "post two" in text and "post one" not in text
    text, _ = render(messages[:2], minMessagesInVariable=0, maxEstimatedTokensInVariable=80)
    assert "latest" in text and "&amp;" not in text
    text, _ = render(messages[:2], minMessagesInVariable=2, maxEstimatedTokensInVariable=80)
    assert text.count("&amp;") == 40
    text, _ = render(messages, window=1)
    assert text.count("<message ") == 1 and "latest" in text


def test_tools_use_original_user_positions_and_keep_exact_text():
    messages = [
        {"role": "user", "content": "early"}, *exchange("a", "expired"),
        {"role": "user", "content": "later"}, *exchange('b"', "line\n  <value>&", "Read&Case"),
    ]
    text, result = render(messages)
    assert "outside tool-history window" in text
    assert "expired" not in text + result
    assert "result: tool_2" in text
    evidence = ElementTree.fromstring(result)
    assert evidence.attrib == {"id": "tool_2", "call_id": 'b"', "tool": "Read&Case", "user_message": "2"}
    assert evidence.findtext("arguments") == '{"a": "one & two"}'
    assert evidence.findtext("output") == "line\n  <value>&"
    text, result = render(messages, toolHistoryWindow={"mode": "last_n_user_messages", "count": 2})
    assert "result: tool_1" in text and "result: tool_2" in text
    assert result.count("expired") == 1


def test_whole_results_share_clamp_with_markup_and_latest_request():
    messages = [{"role": "user", "content": "latest"}, *exchange("x", "output" * 90)]
    text, result = render(messages)
    assert "result: tool_1" in text and "output" * 90 in result
    tool_cost = rough_estimate_token_length(result)
    assert render(messages, maxEstimatedToolHistoryTokens=tool_cost) == (text, result)
    bounded, omitted = render(messages, window=tool_cost + 50)
    assert "latest" in bounded and "tool-history token limit" in bounded
    assert omitted == "" and "result: tool_" not in bounded
    bounded, omitted = render(messages, maxEstimatedToolHistoryTokens=tool_cost - 1)
    assert "tool-history token limit" in bounded and omitted == ""


def test_idless_results_link_by_unique_reported_name_and_keep_mismatches_distinct():
    call = {"role": "assistant", "content": "check", "tool_calls": [
        {"function": {"name": "One", "arguments": {"q": "abc"}}},
        {"function": {"name": "Two", "arguments": {}}},
    ]}
    report = ToolResultMessage({"role": "tool", "content": "failed"}, is_error=True, tool_name="Two")
    text, results = render([{"role": "user", "content": "check"}, call, report,
                            {"role": "tool", "tool_call_id": "different", "content": "unrelated"}])
    assert "One; result not supplied" in text and "Two; result: tool_2" in text
    records = ElementTree.fromstring(f"<results>{results}</results>")
    assert records[0].find("output").get("status") == "not_supplied"
    assert f"One; result not supplied ({records[0].get('id')})" in text
    assert records[1].find("output").get("is_error") == "true"
    assert records[1].findtext("output") == "failed"
    assert records[2].get("status") == "unmatched"
    assert records[2].findtext("output") == "unrelated"
    assert dict(report) == {"role": "tool", "content": "failed"}


def test_tool_image_captions_follow_the_output_and_its_budget():
    messages = [
        {"role": "user", "content": "Check the chart."},
        *exchange("chart", "Plot"),
        DerivedContextMessage(role="user", content="A & B"),
    ]
    messages[2]["images"] = ["data"]
    text, result = render(messages, maxMessagesInConversation=3)
    assert "ReadCase; result: tool_1" in text
    assert "attached_image_description" not in text
    evidence = ElementTree.fromstring(result)
    assert evidence.findtext("output") == "Plot"
    assert evidence.findtext("attached_image_description") == "A & B"
    text, result = render(messages, maxEstimatedToolHistoryTokens=rough_estimate_token_length(result) - 1)
    assert "tool-history token limit" in text and result == ""
    assert "attached_image_description" not in text


def test_compacted_mixed_error_reports_remain_visible_without_bookmark_changes():
    messages = []
    for i in range(3):
        call, result = exchange(str(i), "same text")
        messages.extend([call, ToolResultMessage(result, is_error=i == 1)])
    compact = collapse_duplicate_tool_calls(messages)
    original = collapse_duplicate_tool_calls([dict(m) for m in messages])
    assert compact == original and len(compact) == 2
    assert bookmark_content(compact[-1]) == bookmark_content(original[-1])
    _, results = render(compact)
    assert ElementTree.fromstring(results).find("output").attrib == {
        "is_error": "true", "status": "mixed_error_reports"}


@pytest.fixture
def manager(monkeypatch):
    monkeypatch.setattr(variables, "get_user_config", lambda: {})
    monkeypatch.setattr(variables, "get_chat_template_name", lambda: "_chatonly")
    monkeypatch.setattr(variables, "get_separate_conversation_in_variables", lambda: False)
    monkeypatch.setattr(variables, "MemoryService", Mock)
    monkeypatch.setattr(variables, "TimestampService", Mock)
    return variables.WorkflowVariableManager()


@pytest.mark.parametrize("jinja", [True, False])
def test_history_fields_are_data_even_with_nested_formatting(manager, jinja):
    messages = [{"role": "user", "content": "Keep {private} and {{ private }}", "name": "{private}"},
                *exchange("id{private}", "returned {private}", "Name{private}")]
    messages[1]["tool_calls"][0]["function"]["arguments"] = '{"key":"{private}"}'
    context = ExecutionContext(
        request_id="test", workflow_id="test", discussion_id=None, stream=False,
        messages=replace_brackets_in_list(messages), workflow_config={"private": "DO_NOT_SUBSTITUTE"},
        llm_handler=SimpleNamespace(takes_message_collection=True),
        config=dict(toolHistoryMode="variables", serializeConversation=True, jinja2=jinja,
                    clampPromptToContextWindow=False))
    prompt = ("{{ chat_user_prompt_conversation }}\n{{ tool_call_results }}" if jinja
              else "{chat_user_prompt_conversation}\n{tool_call_results}")
    rendered = manager.apply_variables(prompt, context)
    assert "DO_NOT_SUBSTITUTE" not in rendered
    assert "Keep {private} and {{ private }}" in rendered
    assert 'call_id="id{private}" tool="Name{private}"' in rendered
    assert "{&quot;key&quot;:&quot;{private}&quot;}" in rendered
    assert rendered.count("returned {private}") == 1
    no_tools = manager.apply_variables(prompt.splitlines()[0], context)
    assert "result: tool_" not in no_tools


def test_uncached_captions_are_selected_with_their_own_image_source(monkeypatch, manager):
    messages = [
        {"role": "user", "content": "old", "images": ["a"]},
        {"role": "assistant", "content": "reply"},
        {"role": "user", "content": "latest", "images": ["b", "c"]},
    ]
    context = ExecutionContext(
        request_id="test", workflow_id="test", discussion_id=None, stream=False, messages=messages,
        config=dict(addAsUserMessage=True, message="[IMAGE_BLOCK]", clampPromptToContextWindow=False),
        llm_handler=SimpleNamespace(takes_message_collection=True))
    monkeypatch.setattr(image_nodes.LLMDispatchService, "dispatch", Mock(side_effect=["past", "A&B", "current"]))
    monkeypatch.setattr(image_nodes.cancellation_service, "is_cancelled", lambda _: False)
    monkeypatch.setattr(image_nodes, "LockingService", Mock)
    handler = image_nodes.SpecializedNodeHandler(workflow_manager=Mock(), workflow_variable_service=manager)
    combined = handler.handle_image_processor_node(context)
    assert messages[-2] == {"role": "user", "content": combined}
    assert combined == "past\n-------------\nA&B\n-------------\ncurrent"
    text, _ = render(messages, maxMessagesInConversation=1)
    assert text.count('role="user"') == 1
    assert 'past' not in text
    assert '<attached_image_description>A&amp;B\n-------------\ncurrent</attached_image_description>' in text


@pytest.mark.parametrize("setting", [
    {"toolHistoryWindow": {"mode": "all", "count": 1}},
    {"toolHistoryWindow": {"mode": "last_n_user_messages", "count": False}},
    {"maxEstimatedToolHistoryTokens": -1},
    {"maxMessagesInConversation": 0},
    {"serializeConversation": "true"},
])
def test_bad_history_limits_fail_before_projecting_controlled_values(setting):
    with pytest.raises(ValueError):
        render([], **setting)
