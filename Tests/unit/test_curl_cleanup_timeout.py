"""Exercise both waits for a mocked curl process and inspect diagnostic boundaries."""

import io
import json
import logging
import subprocess
import traceback
from types import SimpleNamespace
from unittest.mock import call

import pytest
import requests

from Middleware.utilities import recovery_utils
from Middleware.workflows.handlers.impl import web_fetch_handler
from Middleware.workflows.handlers.impl.curl_command_handler import CurlCommandHandler
from Middleware.workflows.models.execution_context import ExecutionContext


@pytest.mark.parametrize("cleanup_timeout", [False, True])
@pytest.mark.parametrize("policy", ["raise", "return"])
@pytest.mark.parametrize("node", ["CurlCommand", "WebFetch"])
def test_curl_waits_keep_command_out_of_errors(mocker, caplog, cleanup_timeout, policy, node):
    caplog.set_level(logging.WARNING)
    mocker.patch.object(recovery_utils, "_last_report", {})
    child = mocker.Mock(stdout=io.BytesIO(b"partial"), stderr=io.BytesIO(b"diagnostic"))
    command = ["curl", "synthetic-argument"]
    timeout = subprocess.TimeoutExpired(command, 3, output=b"partial", stderr=b"diagnostic")
    child.wait.side_effect = [timeout, subprocess.TimeoutExpired(command, 1) if cleanup_timeout else -9]
    launch = mocker.patch.object(subprocess, "Popen", return_value=child)
    config = {"type": node, "timeout": 3, "onError": policy}
    if node == "CurlCommand":
        handler = CurlCommandHandler
        config.update(args=command[1:], outputFormat="full")
        error_type = subprocess.TimeoutExpired
    else:
        handler = web_fetch_handler.WebFetchHandler
        mocker.patch.object(web_fetch_handler.shutil, "which", return_value="curl")
        directory = mocker.patch.object(web_fetch_handler.tempfile, "TemporaryDirectory")
        directory.return_value.__enter__.return_value = "unused"
        config.update(transport="curl", url="https://example.invalid/synthetic-argument")
        error_type = requests.exceptions.Timeout
    variables = SimpleNamespace(apply_variables=lambda text, context: text)
    tool = handler(workflow_manager=None, workflow_variable_service=variables)
    context = ExecutionContext("request", "workflow", None, config, [], False)

    if policy == "raise":
        with pytest.raises(error_type) as caught:
            tool.handle(context)
        error = caught.value
        assert error.__context__ is None and error.__cause__ is None
        assert "synthetic-argument" not in "".join(traceback.format_exception(error))
        if node == "CurlCommand":
            assert error.cmd == "curl" and error.timeout == 3
            assert error.stdout is None and error.stderr is None
    else:
        result = tool.handle(context)
        if node == "CurlCommand":
            assert json.loads(result) == {"stdout": "partial", "stderr": "diagnostic", "returncode": None,
                                         "error": "curl timed out after 3 seconds"}
        else:
            assert result == "WebFetch curl request exceeded the 3-second timeout."

    launch.assert_called_once()
    assert child.wait.call_args_list == [call(timeout=3), call(timeout=1)]
    child.kill.assert_called_once()
    assert child.stdout.closed and child.stderr.closed
    assert caplog.records
    assert all(value not in caplog.text for value in ("synthetic-argument", "partial", "diagnostic"))
    if cleanup_timeout:
        assert any(record.levelno == logging.ERROR and "cleanup" in record.message for record in caplog.records)
