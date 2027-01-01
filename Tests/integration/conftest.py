"""Shared fixtures for the shipped memory examples."""

import threading
from pathlib import Path

import pytest

from Middleware.common import instance_global_variables as state
from Middleware.utilities import config_utils
from Middleware.workflows.tools import slow_but_quality_rag_tool


@pytest.fixture
def memory_example(tmp_path, monkeypatch):
    """Read shipped configs while confining discussion data, legacy paths and locks to the test."""
    configs = Path(config_utils.get_project_root_directory_path()) / "Public/Configs"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config_utils, "get_project_root_directory_path", lambda: str(tmp_path))
    monkeypatch.setattr(state, "CONFIG_DIRECTORY", str(configs))
    monkeypatch.setattr(state, "PUBLIC_DIRECTORY", str(tmp_path / "Public"))
    monkeypatch.setattr(state, "DISCUSSION_DIRECTORY", str(tmp_path / "Public/DiscussionIds"))
    monkeypatch.setattr(state, "USER_LEVEL_SQLITE_DIRECTORY", str(tmp_path / "Public/SqlLiteDBs"))
    monkeypatch.setattr(state, "_request_context", threading.local())
    state.set_api_type("openaichatcompletion")
    monkeypatch.setattr(slow_but_quality_rag_tool, "_condensation_locks", {})
