import json
from unittest.mock import MagicMock, mock_open, patch

import pytest

from Middleware.common import instance_global_variables
from Middleware.common.constants import VALID_NODE_TYPES
from Middleware.models.conversation_message import ToolResultMessage
from Middleware.services.prompt_history_service import history_variables
from Middleware.workflows.managers.workflow_manager import WorkflowManager


@pytest.fixture
def mock_dependencies(mocker):
    """Mocks all external dependencies for WorkflowManager and its child components."""
    # Mock service instantiations
    mocker.patch("Middleware.workflows.managers.workflow_manager.LlmHandlerService")
    mocker.patch("Middleware.workflows.managers.workflow_manager.LockingService")
    mocker.patch("Middleware.workflows.managers.workflow_manager.WorkflowVariableManager")

    # Mock handler instantiations
    mocker.patch("Middleware.workflows.managers.workflow_manager.MemoryNodeHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.ToolNodeHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.SpecializedNodeHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.SubWorkflowHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.StandardNodeHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.ContextCompactorHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.WebFetchHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.WebPageFetchHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.CurlCommandHandler")
    mocker.patch("Middleware.workflows.managers.workflow_manager.MCPToolCallHandler")

    # Mock the WorkflowProcessor, which is the primary component orchestrated by the manager
    mock_processor_class = mocker.patch("Middleware.workflows.managers.workflow_manager.WorkflowProcessor")
    mock_processor_instance = MagicMock()
    mock_processor_instance.execute.return_value = iter(["non-streaming result"])
    mock_processor_class.return_value = mock_processor_instance

    # Mock utility functions
    mock_uuid = mocker.patch("uuid.uuid4", return_value="mock-workflow-id")
    mock_extract_id = mocker.patch("Middleware.workflows.managers.workflow_manager.extract_discussion_id")
    mock_remove_tag = mocker.patch("Middleware.workflows.managers.workflow_manager.remove_discussion_id_tag")
    mock_default_path_finder = mocker.patch(
        "Middleware.workflows.managers.workflow_manager.default_get_workflow_path",
        return_value="/fake/path/workflow.json"
    )

    # Mock file I/O for loading workflow configs
    mock_file_open = mocker.patch("builtins.open", mock_open(read_data='{}'))
    mock_json_load = mocker.patch("json.load")

    return {
        "WorkflowProcessor": mock_processor_class,
        "mock_processor_instance": mock_processor_instance,
        "LockingService": mocker.patch('Middleware.workflows.managers.workflow_manager.LockingService'),
        "default_get_workflow_path": mock_default_path_finder,
        "extract_discussion_id": mock_extract_id,
        "remove_discussion_id_tag": mock_remove_tag,
        "json_load": mock_json_load,
        "open": mock_file_open
    }


class TestWorkflowManagerInitialization:
    """Tests the __init__ method of the WorkflowManager."""

    def test_init_default_path_finder(self, mock_dependencies):
        """
        Verifies that the default path finder function is used when no override is provided.
        """
        manager = WorkflowManager(workflow_config_name="test_workflow")
        assert manager.path_finder_func == mock_dependencies["default_get_workflow_path"]

    def test_init_with_user_folder_override(self, mock_dependencies):
        """
        Verifies that a lambda with the correct override is created for the path finder.
        """
        manager = WorkflowManager("test_workflow", workflow_user_folder_override="custom_user")
        manager.path_finder_func("some_workflow")

        mock_dependencies["default_get_workflow_path"].assert_called_once_with(
            "some_workflow", user_folder_override="custom_user"
        )

    def test_init_registers_all_node_handlers(self, mock_dependencies):
        """
        Verifies that the registry contains exactly the node types wired up in
        WorkflowManager.__init__: no missing registrations and no strays.
        """
        manager = WorkflowManager(workflow_config_name="test_workflow")
        expected_node_types = {
            "Standard", "PythonModule", "SlowButQualityRAG",
            # Memory nodes
            "ConversationMemory", "FullChatSummary", "RecentMemory",
            "RecentMemorySummarizerTool", "ChatSummaryMemoryGatheringTool",
            "GetCurrentSummaryFromFile", "chatSummarySummarizer",
            "WriteCurrentSummaryToFileAndReturnIt", "QualityMemory",
            "GetCurrentMemoryFromFile", "GetCurrentStateDocument", "VectorMemorySearch",
            # Tool-based search nodes
            "ConversationalKeywordSearchPerformerTool", "MemoryKeywordSearchPerformerTool",
            "OfflineWikiApiFullArticle", "OfflineWikiApiBestFullArticle",
            "OfflineWikiApiTopNFullArticles", "OfflineWikiApiPartialArticle",
            "OfflineResearcherApiQuickSearch", "OfflineResearcherApiDeepResearch",
            # Other node types
            "CustomWorkflow", "ConditionalCustomWorkflow", "ConversationChunkProcessor", "WorkflowLock",
            "GetCustomFile", "SaveCustomFile", "ImageProcessor", "StaticResponse",
            "ArithmeticProcessor", "Conditional", "StringConcatenator",
            "JsonExtractor", "TagTextExtractor", "DelimitedChunker",
            "ContextCompactor", "WebFetch", "WebPageFetch", "CurlCommand", "MCPToolCall",
        }
        assert set(manager.node_handlers.keys()) == expected_node_types

    def test_registry_matches_valid_node_types_whitelist(self, mock_dependencies):
        """The handler registry and the VALID_NODE_TYPES whitelist must stay in
        lockstep. The processor validates a node's ``type`` against VALID_NODE_TYPES
        and then looks the type up in this registry; a type present in one but not
        the other is a silent bug: an unregistered whitelisted type would default
        to 'Standard' (wrong handler), and a registered-but-non-whitelisted type is
        unreachable. Docs (Workflows.md) require registering a new type in both
        places (plus the handler's dispatch); this test enforces that invariant so a
        drift is caught here rather than in production."""
        manager = WorkflowManager(workflow_config_name="test_workflow")
        assert set(manager.node_handlers.keys()) == set(VALID_NODE_TYPES)


class TestRunWorkflow:
    """Tests the core run_workflow instance method."""

    @pytest.mark.parametrize("name", [None, "", " \t", False])
    def test_missing_workflow_name_prevents_lookup(self, mock_dependencies, name):
        manager = WorkflowManager(workflow_config_name=name)
        messages = [{"role": "user", "content": [{"type": "text", "text": "hello"}]}]

        with pytest.raises(ValueError, match="nonblank workflow name"):
            manager.run_workflow(messages, request_id="req-123")

        mock_dependencies["default_get_workflow_path"].assert_not_called()
        mock_dependencies["open"].assert_not_called()
        mock_dependencies["WorkflowProcessor"].assert_not_called()
        assert messages[0]["content"] == [{"type": "text", "text": "hello"}]

    @pytest.mark.parametrize("name", ["None", " Child "])
    def test_explicit_workflow_name_reaches_loader_unchanged(self, mock_dependencies, name):
        mock_dependencies["json_load"].return_value = {"nodes": [{"type": "Standard"}]}
        WorkflowManager(name).run_workflow([], request_id="req-123", stream=True)

        mock_dependencies["default_get_workflow_path"].assert_called_once_with(name)
        assert mock_dependencies["WorkflowProcessor"].call_args.kwargs["workflow_config_name"] == name

    def test_run_workflow_non_streaming_dict_config(self, mock_dependencies):
        """
        Tests the happy path for a non-streaming request with a modern, dictionary-based workflow config.
        """
        workflow_dict = {"nodes": [{"type": "Standard"}], "custom_var": "value"}
        mock_dependencies["json_load"].return_value = workflow_dict
        manager = WorkflowManager(workflow_config_name="test_workflow")

        result = manager.run_workflow(messages=[], request_id="req-123", stream=False)

        assert result == "non-streaming result"

        # Verify the processor was initialized with correctly parsed config
        call_kwargs = mock_dependencies["WorkflowProcessor"].call_args.kwargs
        assert call_kwargs["workflow_file_config"] == workflow_dict
        assert call_kwargs["configs"] == workflow_dict["nodes"]

    def test_run_workflow_non_streaming_list_config(self, mock_dependencies):
        """
        Tests that the manager correctly handles the legacy list-based workflow format.
        """
        workflow_list = [{"type": "Standard", "title": "Legacy Node"}]
        mock_dependencies["json_load"].return_value = workflow_list
        manager = WorkflowManager(workflow_config_name="test_workflow")

        manager.run_workflow(messages=[], request_id="req-123")

        call_kwargs = mock_dependencies["WorkflowProcessor"].call_args.kwargs
        assert call_kwargs["workflow_file_config"] == {}
        assert call_kwargs["configs"] == workflow_list

    def test_run_workflow_streaming_success(self, mock_dependencies):
        """
        Tests that a streaming workflow correctly returns the generator from the processor.
        """
        mock_generator = iter(["chunk1", "chunk2"])
        mock_dependencies["mock_processor_instance"].execute.return_value = mock_generator
        manager = WorkflowManager(workflow_config_name="test_workflow")

        result = manager.run_workflow(messages=[], request_id="123", stream=True)

        assert result is mock_generator
        assert list(result) == ["chunk1", "chunk2"]

    @pytest.mark.parametrize("yield_values, expected_result, expected_log_msg", [
        ([], None, "Non-streaming workflow returned no output."),
        (["first", "last"], "last", "Expected 1 output from non-streaming workflow, but got 2"),
    ])
    def test_run_workflow_non_streaming_edge_cases(self, mock_dependencies, caplog, yield_values, expected_result,
                                                   expected_log_msg):
        """Tests non-streaming edge cases: no output and multiple outputs."""
        mock_dependencies["mock_processor_instance"].execute.return_value = iter(yield_values)
        manager = WorkflowManager(workflow_config_name="test_workflow")

        result = manager.run_workflow(messages=[], request_id="123")

        assert result == expected_result
        assert expected_log_msg in caplog.text

    def test_run_workflow_handles_discussion_id(self, mock_dependencies):
        """
        Tests that discussion ID is correctly extracted or used if provided.
        """
        messages = [{"role": "user", "content": "[DiscussionId]extracted-id[/DiscussionId] Hello"}]
        manager = WorkflowManager(workflow_config_name="test_workflow")

        # Case 1: discussionId is passed in, so we don't extract
        mock_dependencies["extract_discussion_id"].return_value = "extracted-id"
        manager.run_workflow(messages=messages, request_id="123", discussionId="provided-id")

        assert mock_dependencies["WorkflowProcessor"].call_args.kwargs["discussion_id"] == "provided-id"
        mock_dependencies["extract_discussion_id"].assert_not_called()
        mock_dependencies["remove_discussion_id_tag"].assert_called_once_with(messages)

        # Case 2: discussionId is None, so we extract it
        mock_dependencies["extract_discussion_id"].reset_mock()
        mock_dependencies["remove_discussion_id_tag"].reset_mock()
        manager.run_workflow(messages=messages, request_id="456")

        assert mock_dependencies["WorkflowProcessor"].call_args.kwargs["discussion_id"] == "extracted-id"
        mock_dependencies["extract_discussion_id"].assert_called_once_with(messages)

    def test_run_workflow_forwards_request_scoped_kwargs_to_processor(self, mock_dependencies):
        """
        Verifies that api_key, tools, and tool_choice are forwarded into the
        WorkflowProcessor, and default to None when omitted.
        """
        mock_dependencies["json_load"].return_value = {"nodes": []}
        manager = WorkflowManager(workflow_config_name="test_workflow")
        tools = [{"type": "function", "function": {"name": "get_weather"}}]

        manager.run_workflow(messages=[], request_id="req-123",
                             api_key="sk-test", tools=tools, tool_choice="auto")

        call_kwargs = mock_dependencies["WorkflowProcessor"].call_args.kwargs
        assert call_kwargs["api_key"] == "sk-test"
        assert call_kwargs["tools"] is tools
        assert call_kwargs["tool_choice"] == "auto"

        # Omitted kwargs must arrive as None, not be dropped.
        mock_dependencies["WorkflowProcessor"].reset_mock()
        mock_dependencies["mock_processor_instance"].execute.return_value = iter(["result"])
        manager.run_workflow(messages=[], request_id="req-456")

        call_kwargs = mock_dependencies["WorkflowProcessor"].call_args.kwargs
        assert call_kwargs["api_key"] is None
        assert call_kwargs["tools"] is None
        assert call_kwargs["tool_choice"] is None

    def test_run_workflow_exception_handling(self, mock_dependencies):
        """
        Ensures that locks are cleared even if the workflow execution fails.
        """
        mock_dependencies["open"].side_effect = json.JSONDecodeError("mock error", "", 0)
        manager = WorkflowManager("test_workflow")

        with pytest.raises(json.JSONDecodeError):
            manager.run_workflow(messages=[], request_id="123")

        # The lock cleanup must target this instance and this run's workflow id
        # (uuid.uuid4 is patched to "mock-workflow-id" in the fixture).
        manager.locking_service.delete_node_locks.assert_called_once_with(
            instance_global_variables.INSTANCE_ID, "mock-workflow-id"
        )


@patch("Middleware.workflows.managers.workflow_manager.WorkflowManager")
class TestStaticMethods:
    """Tests the static factory methods of the WorkflowManager."""

    def test_run_custom_workflow(self, MockWorkflowManager):
        """
        Verifies the `run_custom_workflow` static method correctly instantiates
        and calls a WorkflowManager instance with all parameters.
        """
        mock_instance = MockWorkflowManager.return_value

        WorkflowManager.run_custom_workflow(
            workflow_name="my_custom_flow",
            request_id="req-abc",
            discussion_id="disc-123",
            messages=[{"role": "user", "content": "hi"}],
            non_responder=False,
            is_streaming=True,
            first_node_system_prompt_override="sys",
            first_node_prompt_override="prompt",
            scoped_inputs=["input1"],
            workflow_user_folder_override="user_xyz"
        )

        MockWorkflowManager.assert_called_once_with(
            workflow_config_name="my_custom_flow",
            workflow_user_folder_override="user_xyz"
        )
        mock_instance.run_workflow.assert_called_once_with(
            [{"role": "user", "content": "hi"}], "req-abc", "disc-123", nonResponder=False, stream=True,
            first_node_system_prompt_override="sys",
            first_node_prompt_override="prompt",
            scoped_inputs=["input1"],
            api_key=None,
            tools=None,
            tool_choice=None,
        )

    @pytest.mark.parametrize("static_method_name, config_getter_path", [
        ("handle_conversation_memory_parser", "get_active_conversational_memory_tool_name"),
        ("handle_recent_memory_parser", "get_active_recent_memory_tool_name"),
        ("handle_full_chat_summary_parser", "get_chat_summary_tool_workflow_name"),
        ("process_file_memories", "get_file_memory_tool_name"),
    ])
    def test_memory_parser_static_methods(
            self, MockWorkflowManager, mocker, static_method_name, config_getter_path
    ):
        """
        Tests all memory-related static methods to ensure they call the manager
        with the correct workflow name and `nonResponder=True`.
        """
        mock_config_getter = mocker.patch(f'Middleware.workflows.managers.workflow_manager.{config_getter_path}',
                                          return_value="memory_workflow")
        method_to_test = getattr(WorkflowManager, static_method_name)

        method_to_test(request_id="req-mem", discussion_id="disc-mem", messages=[])

        mock_config_getter.assert_called_once()
        MockWorkflowManager.assert_called_once_with(workflow_config_name="memory_workflow")
        mock_instance = MockWorkflowManager.return_value
        mock_instance.run_workflow.assert_called_once_with([], "req-mem", "disc-mem", nonResponder=True, api_key=None)


class TestEmptyContentFilter:
    """Check the messages that survive discussion ID removal in run_workflow."""

    def test_preserves_tool_calls_message_with_empty_content(self, mock_dependencies):
        """An assistant message with tool_calls but empty content survives the filter."""
        messages = [
            {"role": "user", "content": "Do something."},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "f"}}]},
            {"role": "tool", "content": "result", "tool_call_id": "c1"},
            {"role": "assistant", "content": "Done."},
        ]
        mock_dependencies["json_load"].return_value = {"nodes": []}
        manager = WorkflowManager(workflow_config_name="test_workflow")
        manager.run_workflow(messages=list(messages), request_id="req-1")

        passed_messages = mock_dependencies["WorkflowProcessor"].call_args.kwargs["messages"]
        roles = [m["role"] for m in passed_messages]
        assert "tool" in roles
        # The empty-content assistant with tool_calls should survive
        tool_call_msgs = [m for m in passed_messages if m.get("tool_calls")]
        assert len(tool_call_msgs) == 1

    def test_preserves_tool_role_message_with_empty_content(self, mock_dependencies):
        """A tool message with tool_call_id but empty content survives the filter."""
        messages = [
            {"role": "user", "content": "Do something."},
            {"role": "assistant", "content": "calling tool", "tool_calls": [{"id": "c1"}]},
            {"role": "tool", "content": "", "tool_call_id": "c1"},
            {"role": "assistant", "content": "Done."},
        ]
        mock_dependencies["json_load"].return_value = {"nodes": []}
        manager = WorkflowManager(workflow_config_name="test_workflow")
        manager.run_workflow(messages=list(messages), request_id="req-1")

        passed_messages = mock_dependencies["WorkflowProcessor"].call_args.kwargs["messages"]
        tool_msgs = [m for m in passed_messages if m.get("role") == "tool"]
        assert len(tool_msgs) == 1

    @pytest.mark.parametrize("content", ["", None])
    def test_idless_empty_tool_failure_reaches_history(self, mock_dependencies, content):
        messages = [
            {"role": "user", "content": "Check status."},
            {"role": "assistant", "content": content, "tool_calls": [{"function": {"name": "status"}}]},
            ToolResultMessage({"role": "tool", "content": content}, tool_name="status", is_error=True),
        ]
        mock_dependencies["json_load"].return_value = {"nodes": []}
        WorkflowManager("test_workflow").run_workflow(messages, request_id="req-1")
        passed = mock_dependencies["WorkflowProcessor"].call_args.kwargs["messages"]
        assert [m["content"] for m in passed] == ["Check status.", "", ""]
        history = history_variables(passed, {"serializeConversation": True},
                                    include_sysmes=True, multiplier=1, window_budget=None)
        assert "status; result: tool_1" in history["chat_user_prompt_conversation"]
        assert '<output is_error="true"></output>' in history["tool_call_results"]

    def test_raw_content_parts_do_not_turn_images_into_conversation_text(self, mock_dependencies):
        messages = [{"role": "user", "content": [
            {"type": "text", "text": "What is this?"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,example"}},
        ]}]
        mock_dependencies["json_load"].return_value = {"nodes": []}
        WorkflowManager("test_workflow").run_workflow(messages, request_id="req-1")
        passed = mock_dependencies["WorkflowProcessor"].call_args.kwargs["messages"]
        assert passed[0]["content"] == "What is this?"

    def test_still_drops_plain_empty_messages(self, mock_dependencies):
        """Messages with empty content and no tool data are still dropped."""
        messages = [
            {"role": "user", "content": "Hello."},
            {"role": "assistant", "content": ""},
            {"role": "user", "content": "   "},
            {"role": "user", "content": "Real message."},
        ]
        mock_dependencies["json_load"].return_value = {"nodes": []}
        manager = WorkflowManager(workflow_config_name="test_workflow")
        manager.run_workflow(messages=list(messages), request_id="req-1")

        passed_messages = mock_dependencies["WorkflowProcessor"].call_args.kwargs["messages"]
        contents = [m["content"] for m in passed_messages]
        assert "" not in contents
        assert "   " not in contents
        assert "Hello." in contents
        assert "Real message." in contents
