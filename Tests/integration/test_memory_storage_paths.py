"""Verify memory storage precedence across metadata failures and retries."""

import os
from functools import partial
from unittest.mock import patch

import pytest

from Middleware.utilities import config_utils, file_utils, vector_db_utils


@pytest.mark.parametrize("failure", ["denied", "dangling"])
@pytest.mark.parametrize("target", ["keyed_folder", "folder_with_flat_file", "nested_file"])
def test_unavailable_entry_cannot_redirect_discussion_storage(mocker, tmp_path, target, failure):
    root, old = tmp_path / "selected", tmp_path / "installed"
    mocker.patch.object(config_utils, "_resolve_discussions_root", return_value=str(root))
    mocker.patch.object(config_utils, "_legacy_discussions_root", return_value=str(old))
    key = "1234567890abcdef" if target == "keyed_folder" else None
    folder = root / (key or "") / "sample"
    folder.mkdir(parents=True)
    nested = folder / "memories.json"
    prior = b'[{"text_block":"first","hash":"h1"}]'
    nested.write_bytes(prior)
    blocked = str(nested if target == "nested_file" else folder)
    mocker.patch("os.makedirs")
    legacy = old / key / "sample" / "memories.json" if key else root / "sample_memories.json"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_bytes(b"older data")
    stat = os.stat
    isdir = os.path.isdir

    def inspect(path, *args, follow_symlinks=True, **kwargs):
        if str(path) == blocked:
            if failure == "denied":
                raise PermissionError
            if follow_symlinks:
                raise FileNotFoundError
        elif str(path) == str(nested):
            raise FileNotFoundError
        return stat(path, *args, follow_symlinks=follow_symlinks, **kwargs)

    update = [("second", "h2")]
    # Native path predicates can bypass the Python stat function on Windows.
    with (patch("os.stat", inspect), patch("os.lstat", partial(inspect, follow_symlinks=False)),
          patch("os.path.isdir", lambda path: str(path) != blocked and isdir(path))):
        path = config_utils.get_discussion_memory_file_path("sample", key)
        assert path == str(nested)
        with pytest.raises(OSError):
            file_utils.update_chunks_with_hashes(update, path)
    assert nested.read_bytes() == prior
    assert legacy.read_bytes() == b"older data"
    path = config_utils.get_discussion_memory_file_path("sample", key)
    assert path == str(nested)
    file_utils.update_chunks_with_hashes(update, path)
    assert file_utils.read_chunks_with_hashes(path) == [("first", "h1"), ("second", "h2")]
    assert legacy.read_bytes() == b"older data"


@pytest.mark.parametrize("denied_location", ["selected", "installed"])
def test_get_db_path_denied_metadata_cannot_redirect_to_legacy(mocker, tmp_path, denied_location):
    selected = str(tmp_path / "vector_memory.db")
    legacy = str(tmp_path / "legacy.db")
    blocked = selected if denied_location == "selected" else legacy
    mocker.patch.object(config_utils, "get_discussion_folder_path", return_value=str(tmp_path))
    mocker.patch.object(vector_db_utils, "_legacy_vector_db_path", return_value=legacy)
    mocker.patch.object(vector_db_utils, "_legacy_vector_db_path_cwd", return_value=str(tmp_path / "cwd.db"))
    stat = os.stat
    isfile = os.path.isfile

    def denied(path, *args, **kwargs):
        if str(path) == blocked:
            raise PermissionError
        return stat(path, *args, **kwargs)

    (tmp_path / "legacy.db").write_bytes(b"legacy")
    (tmp_path / "cwd.db").write_bytes(b"older")
    with (patch("os.stat", denied), patch("os.lstat", denied),
          patch("os.path.isfile", lambda path: str(path) != blocked and isfile(path))):
        assert vector_db_utils.get_db_connection("sample") is None
    assert not (tmp_path / "vector_memory.db").exists()
    assert (tmp_path / "legacy.db").read_bytes() == b"legacy"
    assert (tmp_path / "cwd.db").read_bytes() == b"older"
    assert vector_db_utils._get_db_path("sample") == legacy
