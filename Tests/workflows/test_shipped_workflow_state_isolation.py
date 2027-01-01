"""Regression coverage for mutable state paths in shipped workflows."""

import json
from pathlib import Path

import pytest

from Middleware.utilities.config_utils import get_project_root_directory_path


def _walk_dicts(value):
    """Visit mappings at any nesting depth.

    Args:
        value (object): A decoded JSON value.

    Yields:
        dict: Each mapping in the value, including the root if applicable.
    """
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _walk_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _walk_dicts(child)


def _unscoped_paths(config):
    """Find mutable paths outside discussion storage.

    Args:
        config (dict or list): A workflow definition.

    Yields:
        tuple: The field name and offending path, or None for a missing path.
    """
    for node in _walk_dicts(config):
        if node.get("type") == "SaveCustomFile":
            fields = ["filepath"]
        elif node.get("type") == "ConversationChunkProcessor":
            fields = ["cursorDirectory"]
            if "returnFile" in node:
                fields.append("returnFile")
        else:
            continue
        for field in fields:
            path = node.get(field)
            if field == "cursorDirectory" and path == "{Discussion_Directory}":
                continue
            if not isinstance(path, str) or not path.startswith("{Discussion_Directory}/"):
                yield field, path


def test_shipped_workflow_state_paths_are_scoped_to_the_discussion():
    """Check every shipped graph for shared mutable output paths."""
    root = Path(get_project_root_directory_path()) / "Public/Configs/Workflows"
    paths = list(root.rglob("*.json"))
    assert paths, "No shipped workflows were inspected"
    for path in paths:
        config = json.loads(path.read_text(encoding="utf-8"))
        assert not list(_unscoped_paths(config)), path


def test_static_template_reads_can_coexist_with_discussion_scoped_state():
    """Allow shared read-only inputs alongside discussion-specific outputs."""
    config = {"nodes": [
        {"type": "GetCustomFile", "filepath": "shared/template.txt"},
        {"type": "SaveCustomFile", "filepath": "{Discussion_Directory}/state.txt"},
        {"type": "ConversationChunkProcessor", "cursorDirectory": "{Discussion_Directory}",
         "returnFile": "{Discussion_Directory}/notes.txt"},
    ]}
    assert not list(_unscoped_paths(config))


@pytest.mark.parametrize(("node", "violation"), [
    ({"type": "SaveCustomFile", "filepath": "shared/state.txt"}, ("filepath", "shared/state.txt")),
    ({"type": "SaveCustomFile"}, ("filepath", None)),
    ({"type": "ConversationChunkProcessor", "cursorDirectory": "shared"}, ("cursorDirectory", "shared")),
    ({"type": "ConversationChunkProcessor", "cursorDirectory": "{Discussion_Directory}/cursors",
      "returnFile": "shared/notes.txt"}, ("returnFile", "shared/notes.txt")),
])
def test_state_check_flags_unscoped_paths_in_nested_nodes(node, violation):
    """Detect unsafe paths inside nested workflow nodes.

    Args:
        node (dict): A node with a missing or shared output path.
        violation (tuple): Expected field and path reported by the check.
    """
    assert list(_unscoped_paths({"nodes": [node]})) == [violation]
