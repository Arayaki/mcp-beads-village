import os
import subprocess
from unittest.mock import patch, MagicMock

import pytest

from beads_village.cli_backend import BackendType, detect_backend, BeadsBackend


def test_backend_type_enum():
    assert BackendType.BD.value == "bd"
    assert BackendType.BR.value == "br"


def test_detect_bd():
    with patch(
        "shutil.which", side_effect=lambda cmd: "/usr/bin/bd" if cmd == "bd" else None
    ):
        result = detect_backend()
    assert result == BackendType.BD


def test_detect_br_fallback():
    with patch(
        "shutil.which", side_effect=lambda cmd: "/usr/bin/br" if cmd == "br" else None
    ):
        result = detect_backend()
    assert result == BackendType.BR


def test_detect_none_raises():
    with patch("shutil.which", return_value=None):
        with pytest.raises(FileNotFoundError, match="No beads CLI found"):
            detect_backend()


def test_detect_env_override():
    with patch.dict(os.environ, {"BEADS_BACKEND": "br"}):
        with patch("shutil.which", return_value="/usr/bin/br"):
            result = detect_backend()
    assert result == BackendType.BR


def test_run_json():
    backend = BeadsBackend(BackendType.BD, working_dir="/tmp/test")
    fake_result = MagicMock()
    fake_result.returncode = 0
    fake_result.stdout = b'{"id":"bd-1","title":"Test"}'
    fake_result.stderr = b""

    with patch("subprocess.run", return_value=fake_result) as mock_run:
        result = backend.run("show", "bd-1")

    assert result == {"id": "bd-1", "title": "Test"}
    cmd = mock_run.call_args[0][0]
    assert cmd[0] == "bd"
    assert "show" in cmd
    assert "bd-1" in cmd


def test_run_error():
    backend = BeadsBackend(BackendType.BD, working_dir="/tmp/test")
    fake_result = MagicMock()
    fake_result.returncode = 1
    fake_result.stdout = b""
    fake_result.stderr = b"issue not found"

    with patch("subprocess.run", return_value=fake_result):
        result = backend.run("show", "bd-999")

    assert "error" in result
    assert "issue not found" in result["error"]
