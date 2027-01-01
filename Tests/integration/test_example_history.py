"""Check the authored conversation at the model boundary of shipped workflows."""

from xml.etree import ElementTree

import pytest

from Middleware.api.workflow_gateway import handle_user_prompt
from Middleware.common import instance_global_variables as state
from Middleware.llmapis.llm_api import LlmApiService
from Middleware.services.llm_dispatch_service import LLMDispatchService
from Middleware.utilities.text_utils import rough_estimate_token_length
from Middleware.workflows.tools.offline_wikipedia_api_tool import OfflineWikiApiClient


@pytest.mark.parametrize("profile, route, calls", [
    ("chat-ui", "general", 1),
    ("chat-ui", "task", 1),
    ("chat-ui-cot", "general-reasoning", 2),
    ("chat-ui-cot-v2", "general-reasoning", 2),
    ("chat-ui-discussionid", "general", 1),
    ("chat-ui-cot-discussionid", "general-reasoning", 2),
    ("chat-ui-cot-v2-discussionid", "general-reasoning", 2),
])
def test_shared_history_links_evidence_once(memory_example, mocker, profile, route, calls):
    """Follow the selected wrapper through any reasoning step to the final reply."""
    mocker.patch.object(state, "USERS", [profile])
    state.set_workflow_override(route)
    provider = mocker.patch.object(LlmApiService, "get_response_from_llm", return_value="Recorded.")
    request = "Check A & B <now> with {agent1Output}."
    output = 'A < B & {"item":"{agent2Input}"}'
    history = [
        {"role": "system", "content": "Use one sentence."},
        {"role": "assistant", "name": "Guide", "content": "Ready."},
        {"role": "user", "name": "A & B", "content": request},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "read-1", "type": "function", "function": {"name": "read", "arguments": '{"key":"A"}'}}
        ]},
        {"role": "tool", "tool_call_id": "read-1", "content": output},
    ]
    handle_user_prompt("example", history, stream=False)
    assert provider.call_count == calls
    for call in provider.call_args_list:
        messages = call.kwargs["conversation"]
        assert [m["role"] for m in messages] == ["system", "user"]
        assert messages[0]["content"].count("Use one sentence.") == 1
        prompt = messages[1]["content"]
        assert "There were no images" not in prompt
        assert "<attached_image_description>" not in prompt
        assert prompt.count("<conversation>") == prompt.count("<tool_results>") == 1
        xml = prompt[prompt.index("<conversation>"):prompt.index("</conversation>") + len("</conversation>")]
        rows = ElementTree.fromstring(xml)
        user = rows.find("message[@role='user']")
        assert user.get("speaker") == "A & B" and user.text == request
        assert "<next_speaker>Guide</next_speaker>" in prompt
        records = prompt[prompt.index("<tool_results>"):prompt.index("</tool_results>") + len("</tool_results>")]
        record, = ElementTree.fromstring(records)
        assert record.get("call_id") == "read-1" and record.get("tool") == "read"
        assert record.findtext("output") == output
        assert prompt.count("{agent2Input}") == 1
        assert f"result: {record.get('id')}" in rows[-1].text


def test_wiki_uses_history_only_for_context_and_reply(memory_example, mocker):
    """Keep the topic and answer grounded without sending XML to the article lookup."""
    mocker.patch.object(state, "USERS", ["_wikipedia_quick_workflow"])
    lookup = mocker.patch.object(OfflineWikiApiClient, "get_top_full_wiki_article_by_prompt",
                                 return_value=["Sample article about tides."])
    provider = mocker.patch.object(LlmApiService, "get_response_from_llm",
                                   side_effect=["Tides", "Search for tides", "Tides", "Article summary.", "Reply."])
    handle_user_prompt("wiki", [{"role": "user", "content": "Explain tides."}], stream=False)
    lookup.assert_called_once_with("Tides")
    assert provider.call_count == 5
    for call in (provider.call_args_list[0], provider.call_args_list[-1]):
        fields = call.kwargs
        text = fields["conversation"][-1]["content"] if fields.get("conversation") else fields["prompt"]
        assert '<message role="user" speaker="User">Explain tides.</message>' in text


@pytest.mark.parametrize("profile, searches, memory_tokens", [
    ("_wikipedia_quick_workflow", 1, 0),
    ("_wikipedia_multi_step_workflow", 4, 0),
    ("_example_project_manager_with_vector_memory", 0, 800 + 5 * 800),
    ("_example_tabletop_game_master_with_file_memory", 0, 800),
    ("chat-ui", 0, 0),
])
def test_example_responder_reserves_context_for_records(memory_example, mocker, profile, searches, memory_tokens):
    """Budget the final XML prompt together with memory, search results and reply.

    Args:
        profile (str): Shipped user profile.
        searches (int): Number of article summaries and query strings supplied to the responder.
        memory_tokens (int): Allowance for a recap or a brief plus five search hits.
    """
    mocker.patch.object(state, "USERS", [profile])
    if profile == "chat-ui":
        state.set_workflow_override("general")
    lookup = mocker.patch.object(OfflineWikiApiClient, "get_top_full_wiki_article_by_prompt",
                                 return_value=["Sample article about tides."])
    provider = mocker.patch.object(LlmApiService, "get_response_from_llm", return_value="Tides")
    dispatch = mocker.spy(LLMDispatchService, "dispatch")
    history = [
        {"role": "user", "content": "Earlier topic. " * 7000},
        {"role": "assistant", "content": "The water level changes."},
        {"role": "user", "content": "Explain tides."},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "reading", "type": "function", "function": {"name": "gauge", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "reading", "content": "High tide at noon."},
    ]
    handle_user_prompt("context", history, stream=False)
    assert lookup.call_count == searches
    system, prompt = [row["content"] for row in provider.call_args.kwargs["conversation"]]
    assert "Earlier topic." not in prompt
    assert "The water level changes." in prompt and "Explain tides." in prompt
    assert prompt.count("High tide at noon.") == 1
    assert system.count("Keywords used: Tides") == searches
    assert "2025-06" not in system
    context = dispatch.call_args.kwargs["context"]
    llm = context.llm_handler.llm
    xml = context.config["maxEstimatedTokensInVariable"] + context.config["maxEstimatedToolHistoryTokens"]
    records = memory_tokens + searches * (4000 + 300)
    total = rough_estimate_token_length(system) + xml + records + llm.max_tokens
    assert llm.endpoint_file["maxContextTokenSize"] - total >= 1500


@pytest.mark.parametrize("profile", [
    "chat-ui", "chat-ui-cot", "chat-ui-cot-v2",
    "chat-ui-discussionid", "chat-ui-cot-discussionid", "chat-ui-cot-v2-discussionid",
])
@pytest.mark.parametrize("route", ["general", "fast", "task", "general-reasoning", "fast-reasoning"])
def test_shared_context_leaves_room_for_instructions(memory_example, mocker, profile, route):
    """Check the resolved budgets, including the full reasoning passed to the responder."""
    mocker.patch.object(state, "USERS", [profile])
    state.set_workflow_override(route)
    mocker.patch.object(LlmApiService, "get_response_from_llm", return_value="Recorded.")
    dispatch = mocker.spy(LLMDispatchService, "dispatch")
    handle_user_prompt("example", [{"role": "user", "content": "Compare the options."}], stream=False)

    assert dispatch.call_count == (2 if "-cot" in profile and route.endswith("-reasoning") else 1)
    handoff = 0
    for call in dispatch.call_args_list:
        context = call.kwargs["context"]
        node = context.config
        llm = context.llm_handler.llm
        window = llm.endpoint_file["maxContextTokenSize"]
        assert window == 65536
        assert node["minMessagesInVariable"] == 0
        history = node["maxEstimatedTokensInVariable"]
        tools = node["maxEstimatedToolHistoryTokens"]
        assert history > 0 and tools > 0 and llm.max_tokens > 0
        assert window - (history + tools + handoff + llm.max_tokens) >= 12000
        thinking = llm.endpoint_file["presetSamplers"].get("chat_template_kwargs", {}).get("thinking_budget", 0)
        assert thinking < llm.max_tokens
        handoff = llm.max_tokens
