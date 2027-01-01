# Middleware/utilities/recovery_utils.py
"""Report persistent feature failures without logging conversation data."""

import logging
import threading
import time

_logger = logging.getLogger(__name__)
_report_lock = threading.Lock()
_last_report: dict[tuple[str, str], float] = {}


def report_degradation(feature: str, message: str) -> None:
    """Report a degraded operation at most once per minute per process.

    Args:
        feature (str): Fixed feature label, independent of user or discussion.
        message (str): Fixed explanation and next step without request or exception data.
    """
    key = (feature, message)
    with _report_lock:
        now = time.monotonic()
        previous = _last_report.get(key)
        if previous is not None and now - previous < 60:
            return
        _last_report[key] = now

    try:
        _logger.error("%s: %s", feature, message)
    except Exception:
        # A failed diagnostic sink must not abort the remaining workflow.
        pass
