"""Verify that display limits and template expansion preserve tool evidence."""

from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from Middleware.api.workflow_gateway import collapse_duplicate_tool_calls
from Middleware.models.conversation_message import ToolResultMessage
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.services.prompt_history_service import history_variables
from Middleware.utilities.text_utils import rough_estimate_token_length
from Middleware.workflows.managers import workflow_variable_manager as variables
from Middleware.workflows.models.execution_context import ExecutionContext


def call(name):
    return {"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": name, "arguments": {}}}]}


def test_conflicting_idless_reports_remain_unmatched_even_with_mixed_errors():
    messages = [{"role": "user", "content": "Check"}]
    for name in ("lookup", "other", "lookup"):
        messages.extend([call("lookup"), ToolResultMessage(
            {"role": "tool", "content": "same"}, tool_name=name, is_error=name == "other")])
    fields = history_variables(collapse_duplicate_tool_calls(messages), dict(serializeConversation=True),
                               include_sysmes=True, multiplier=1, window_budget=None)
    records = ElementTree.fromstring(f"<results>{fields['tool_call_results']}</results>")
    assert records[0].find("output").get("status") == "not_supplied"
    assert records[1].get("status") == "unmatched" and records[1].get("tool") == "other"
    assert records[1].find("output").attrib == {
        "mixed_tool_names": "true", "is_error": "true", "status": "mixed_error_reports"}


@pytest.mark.parametrize("chat", [False, True])
def test_filtering_does_not_resolve_ambiguous_calls(chat):
    def render(messages, limit=None):
        fields = history_variables(
            [{"role": "user", "content": "Check"}, *messages],
            dict(serializeConversation=True, maxMessagesInConversation=limit),
            include_sysmes=chat, multiplier=1, window_budget=None)
        records = ElementTree.fromstring(f"<results>{fields['tool_call_results']}</results>")
        return fields["chat_user_prompt_conversation"], records

    by_name = {"role": "tool", "tool_name": "lookup", "content": "Found"}
    by_id = {"role": "tool", "tool_call_id": "a", "content": "Found"}
    system = {"role": "system", "content": "Intervening"}
    for messages in ([call("lookup"), by_name], [call("lookup"), system, by_id]):
        dialogue, records = render(messages)
        assert "lookup; result: tool_1" in dialogue and len(records) == 1
        assert records[0].findtext("output") == "Found"
    dialogue, records = render([call("lookup"), system, by_name])
    assert ("Intervening" in dialogue) == chat
    assert "lookup; result not supplied" in dialogue
    assert records[-1].get("status") == "unmatched"
    for limit in (None, 3):
        dialogue, records = render([call("earlier"), call("later"), by_id], limit)
        assert ("earlier" in dialogue) == (limit is None)
        assert "later; result not supplied" in dialogue
        assert records[-1].get("status") == "unmatched" and records[-1].findtext("output") == "Found"


@pytest.fixture
def dispatch(monkeypatch):
    monkeypatch.setattr(variables, "get_user_config", lambda: {
        "userWideWorkflowVariables": {"reports": "{tool_call_results}"}})
    monkeypatch.setattr(variables, "get_chat_template_name", lambda: "_chatonly")
    monkeypatch.setattr(variables, "get_separate_conversation_in_variables", lambda: False)
    monkeypatch.setattr(variables, "MemoryService", Mock)
    monkeypatch.setattr(variables, "TimestampService", Mock)
    llm = SimpleNamespace(max_tokens=100, endpoint_file={"maxContextTokenSize": 800},
                          get_response_from_llm=Mock(return_value="Answer"))
    context = ExecutionContext(
        request_id="test", workflow_id="test", discussion_id=None, stream=False,
        messages=[{"role": "user", "content": "Earlier " * 30}, {"role": "user", "content": "Check"},
                  call("lookup"), {"role": "tool", "tool_call_id": "a", "content": "Found " * 25}],
        config=dict(toolHistoryMode="variables", serializeConversation=True, clampPromptToContextWindow=True),
        workflow_config={"records": "{tool_call_results}", "sections": {
            "tools": "{tool_call_results}", "tools.xml": "{tool_call_results}"
        }},
        llm_handler=SimpleNamespace(takes_message_collection=True, llm=llm),
        workflow_variable_service=variables.WorkflowVariableManager())

    def run(prompt, system="Answer.", **settings):
        context.config.update(prompt=prompt, systemPrompt=system, **settings)
        assert LLMDispatchService.dispatch(context) == "Answer"
        return "\n".join(message["content"] for message in llm.get_response_from_llm.call_args.kwargs["conversation"])

    return run


@pytest.mark.parametrize("field", ["records", "reports", "sections[tools]", "sections[tools.xml]"])
def test_nested_tool_records_and_dialogue_share_the_endpoint_budget(dispatch, field):
    conversation = "{chat_user_prompt_conversation}"
    direct = dispatch("{tool_call_results} " + conversation)
    assert "result: tool_1" in direct and "Earlier" not in direct and "Found" in direct
    assert rough_estimate_token_length(direct) <= 188
    nested = "{" + field + "}"
    assert dispatch(nested + " " + conversation) == direct
    assert dispatch(conversation, nested) == dispatch(conversation, "{tool_call_results}")
    omitted = dispatch(nested + " " + conversation, maxEstimatedToolHistoryTokens=0)
    assert "tool-history token limit" in omitted and "Found" not in omitted and "Earlier" in omitted


@pytest.mark.parametrize("jinja", [False, True])
def test_literal_mentions_do_not_create_links_to_missing_records(dispatch, jinja):
    conversation = "{{ chat_user_prompt_conversation }}" if jinja else "{chat_user_prompt_conversation}"
    literal = dispatch("tool_call_results omitted " + conversation, jinja2=jinja)
    assert "result: tool_" not in literal and "Found" not in literal and "Earlier" in literal
    field = "{{ tool_call_results }}" if jinja else "{tool_call_results}"
    actual = dispatch(field + " " + conversation, jinja2=jinja)
    assert "result: tool_1" in actual and "Found" in actual and "Earlier" not in actual
