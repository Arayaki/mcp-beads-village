import pytest
from beads_village.helpers import j, path_hash, normalize_path, to_posix_path


def test_j_compact_json():
    assert j({"a": 1}) == '{"a":1}'


def test_path_hash_deterministic():
    assert path_hash("src/foo.py") == path_hash("src/foo.py")
    assert len(path_hash("src/foo.py")) == 32


def test_normalize_path_relative():
    result = normalize_path("src/foo.py")
    assert "/" in result


def test_normalize_path_traversal_blocked():
    with pytest.raises(ValueError, match="outside workspace"):
        normalize_path("../../etc/passwd")


def test_to_posix_path():
    assert to_posix_path("src\\foo\\bar.py") == "src/foo/bar.py"
