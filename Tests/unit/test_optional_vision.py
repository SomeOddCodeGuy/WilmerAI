"""Check optional caption failures, retry eligibility and cancellation at the node boundary."""

import pytest

from Middleware.exceptions.early_termination_exception import EarlyTerminationException
from Middleware.exceptions.invalid_llm_response_error import InvalidLlmResponseError
from Middleware.models.generated_text import CappedText
from Middleware.workflows.handlers.impl import specialized_node_handler as nodes
from Middleware.workflows.models.execution_context import ExecutionContext


@pytest.fixture
def vision(mocker):
    mocker.patch.object(nodes, "LockingService")
    variables = mocker.Mock()
    variables.apply_variables.side_effect = lambda prompt, context: prompt
    handler = nodes.SpecializedNodeHandler(workflow_manager=mocker.Mock(), workflow_variable_service=variables)
    mocker.patch.object(nodes, "get_discussion_vision_responses_file_path", return_value="cache")
    mocker.patch.object(nodes, "read_vision_responses", return_value={})
    write = mocker.patch.object(nodes, "write_vision_responses")
    dispatch = mocker.patch.object(nodes.LLMDispatchService, "dispatch")
    report = mocker.patch.object(nodes, "report_degradation")

    def run(messages, discussion="charts"):
        context = ExecutionContext(
            request_id="turn", workflow_id="charts", discussion_id=discussion, stream=False, messages=messages,
            config=dict(type="ImageProcessor", maintenanceFailurePolicy="optional", addAsUserMessage=True,
                        saveVisionResponsesToDiscussionId=True, message="[IMAGE_BLOCK]"))
        return handler.handle(context)

    return run, dispatch, write, report


@pytest.mark.parametrize("discussion", [None, "charts"])
def test_failed_retry_after_output_limit_keeps_caption_eligible(vision, discussion):
    run, dispatch, write, report = vision
    source = dict(role="user", content="Describe.", images=["plot"])
    dispatch.side_effect = [CappedText("Axis"), InvalidLlmResponseError("bad result"), "Axis and key"]
    assert run([source], discussion) == "Axis"
    follow_up = [source, dict(role="user", content="What are the units?")]
    assert run(follow_up, discussion) == ""
    assert len(follow_up) == 2
    report.assert_called_once()
    write.assert_not_called()
    assert run([source], discussion) == "Axis and key"
    assert dispatch.call_count == 3
    if discussion:
        write.assert_called_once()
        assert "Axis and key" in write.call_args.args[1].values()
    else:
        write.assert_not_called()


@pytest.mark.parametrize("cancelled", [True, False])
def test_cancellation_stops_optional_work_before_save_or_injection(vision, mocker, cancelled):
    run, dispatch, write, report = vision
    messages = [dict(role="user", content=item, images=[item]) for item in ("chart", "key", "table")]
    dispatch.side_effect = ["Chart", TimeoutError() if cancelled else EarlyTerminationException("stop"), "Table"]
    mocker.patch.object(nodes.cancellation_service, "is_cancelled",
                        side_effect=lambda _: cancelled and dispatch.call_count == 2)
    with pytest.raises(EarlyTerminationException):
        run(messages)
    assert dispatch.call_count == 2
    assert [message["content"] for message in messages] == ["chart", "key", "table"]
    write.assert_not_called()
    report.assert_not_called()


def test_failed_cache_update_keeps_available_description(vision):
    run, dispatch, write, report = vision
    dispatch.return_value = "Plot details"
    write.side_effect = OSError("private storage detail")
    source = dict(role="user", content="Describe.", images=["plot"])
    messages = [source]
    assert run(messages) == "Plot details"
    assert messages[1]["content"] == "Plot details"
    report.assert_called_once()
    assert "private storage detail" not in str(report.call_args)
    write.side_effect = None
    assert run([source]) == "Plot details"
    assert write.call_count == dispatch.call_count == 2
