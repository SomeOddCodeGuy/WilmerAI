"""Exercise degraded operation reporting with the server's default console settings."""

import logging
import runpy

from Middleware.common import instance_global_variables as state
from Middleware.utilities import recovery_utils


def test_default_console_reports_repeated_failure_without_flooding(mocker, capsys):
    mocker.patch.object(state, "USERS", [])
    mocker.patch.object(state, "RUNTIME_MODE", "workflow")
    mocker.patch.object(state, "FILE_LOGGING", None)
    mocker.patch.object(state, "initialize_request_semaphore")
    mocker.patch.object(state, "clear_request_user")
    mocker.patch("Middleware.utilities.config_utils.get_user_config", return_value={})
    mocker.patch("Middleware.services.locking_service.LockingService")
    mocker.patch("Middleware.api.api_server.ApiServer")
    configure = mocker.patch.object(logging, "basicConfig")
    runpy.run_module("server")
    settings = configure.call_args.kwargs
    assert settings["level"] == logging.ERROR
    console, = settings["handlers"]
    assert type(console) is logging.StreamHandler

    # Exercise the real handler without modifying pytest's root logger.
    console.setFormatter(logging.Formatter(settings["format"]))
    logger = logging.Logger("memory", settings["level"])
    logger.addHandler(console)
    mocker.patch.object(recovery_utils, "_logger", logger)
    mocker.patch.object(recovery_utils, "_last_report", {})
    mocker.patch.object(recovery_utils, "time").monotonic.side_effect = [0, 10, 11, 60]
    for feature in ("Recap", "Recap", "Vision", "Recap"):
        recovery_utils.report_degradation(feature, "Update pending.")
    output = capsys.readouterr().err
    assert output.count("Recap: Update pending.") == 2
    assert output.count("Vision: Update pending.") == 1


def test_failed_console_does_not_block_continuation(mocker):
    mocker.patch.object(recovery_utils, "_last_report", {})
    emit = mocker.patch.object(recovery_utils._logger, "error", side_effect=OSError)
    recovery_utils.report_degradation("Memory", "Unable to save.")
    emit.assert_called_once()
