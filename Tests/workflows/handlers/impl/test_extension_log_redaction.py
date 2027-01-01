"""A synthetic curl invocation must honor request log redaction before execution."""
import logging
from unittest.mock import Mock

from Middleware.utilities.sensitive_logging_utils import (
    clear_encryption_context, set_encryption_context,
)
from Middleware.workflows.handlers.impl.curl_command_handler import CurlCommandHandler
from Middleware.workflows.models.execution_context import ExecutionContext


def test_curl_arguments_are_redacted_when_request_redaction_is_active(caplog, monkeypatch):
    variables = Mock()
    variables.apply_variables.side_effect = lambda template, context: template
    handler = CurlCommandHandler(Mock(), variables)
    execute = Mock(return_value='ok')
    monkeypatch.setattr(handler, '_execute', execute)
    marker = 'synthetic-private-request-marker'
    context = ExecutionContext(
        request_id='review-log-redaction', workflow_id='review', discussion_id=None,
        messages=[], stream=False,
        config={'type': 'CurlCommand', 'args': ['--data-raw', marker, 'https://example.com/']},
    )
    caplog.set_level(logging.DEBUG, logger=handler.__module__)
    set_encryption_context(True)
    try:
        assert handler.handle(context) == 'ok'
        execute.assert_called_once()
        assert marker not in caplog.text
    finally:
        clear_encryption_context()


def test_curl_diagnostics_never_include_credentials_even_without_redaction(caplog, monkeypatch):
    variables = Mock()
    variables.apply_variables.side_effect = lambda template, context: template
    handler = CurlCommandHandler(Mock(), variables)
    monkeypatch.setattr(handler, '_execute', Mock(return_value='ok'))
    marker = 'synthetic-command-credential'
    context = ExecutionContext(request_id='credential-log', workflow_id='test', discussion_id=None,
        messages=[], stream=False, config={'type': 'CurlCommand',
        'args': ['--header', 'Authorization: Bearer ' + marker, 'https://example.com/']})
    caplog.set_level(logging.DEBUG, logger=handler.__module__)
    clear_encryption_context()
    assert handler.handle(context) == 'ok'
    assert marker not in caplog.text
