from unittest.mock import patch, MagicMock

import pytest

from beads_village.cli_backend import BeadsBackend, require_br


def _nodb(cmd):
    """argv without the forced `--db=` token (it is tested in test_sec_r6.py)."""
    assert sum(t.startswith("--db=") for t in cmd) == 1
    return [t for t in cmd if not t.startswith("--db=")]


def _fake(rc, stdout=b"", stderr=b""):
    f = MagicMock()
    f.returncode = rc
    f.stdout = stdout
    f.stderr = stderr
    return f


def test_require_br_found():
    with patch("shutil.which", return_value="/usr/bin/br"):
        assert require_br() == "/usr/bin/br"


def test_require_br_missing_has_install_hint():
    with patch("shutil.which", return_value=None):
        with pytest.raises(FileNotFoundError, match="cargo install"):
            require_br()


def test_run_json():
    backend = BeadsBackend(working_dir="/tmp/test")
    out = b'{"id":"br-1","title":"Test"}'
    with patch("subprocess.run", return_value=_fake(0, out)) as mock_run:
        result = backend.run("show", "br-1")

    assert result == {"id": "br-1", "title": "Test"}
    cmd = _nodb(mock_run.call_args[0][0])
    assert cmd == ["br", "show", "--json", "--", "br-1"]


def test_run_error_from_stderr():
    backend = BeadsBackend(working_dir="/tmp/test")
    with patch("subprocess.run", return_value=_fake(1, stderr=b"issue not found")):
        result = backend.run("show", "br-999")
    assert result == {"error": "issue not found"}


def test_run_unwraps_list_envelope():
    b = BeadsBackend("/tmp")
    out = b'{"issues":[{"id":"x-1"}],"total":1,"limit":0,"offset":0,"has_more":false}'
    with patch("subprocess.run", return_value=_fake(0, out)):
        assert b.run("list") == [{"id": "x-1"}]


def test_run_reads_json_error_from_stdout():
    b = BeadsBackend("/tmp")
    out = b'{"error":{"code":"ALREADY_INITIALIZED","message":"Already initialized"}}'
    with patch("subprocess.run", return_value=_fake(2, out)):
        r = b.run("init")
    assert r == {
        "error": "ALREADY_INITIALIZED: Already initialized",
        "code": "ALREADY_INITIALIZED",
    }


def test_sync_cmds():
    assert [_nodb(c) for c in BeadsBackend("/tmp").sync_cmds()] == [
        ["br", "sync", "--flush-only", "--json"],
        ["br", "sync", "--import-only", "--json"],
    ]


def test_doctor_cmd_is_check_only_unless_repair():
    b = BeadsBackend("/tmp")
    assert _nodb(b.doctor_cmd()) == ["br", "doctor", "--json"]
    assert _nodb(b.doctor_cmd(repair=True)) == ["br", "doctor", "--repair", "--json"]


def test_do_sync_runs_flush_then_import():
    import contextlib

    b = BeadsBackend("/tmp")
    b.import_guard = lambda: contextlib.nullcontext(None)  # the import guard has its own tests (test_sec_r8.py)
    with patch("subprocess.run", return_value=_fake(0)) as mock_run:
        result = b.do_sync()
    assert result["ok"] == 1
    assert [c[0][0] for c in mock_run.call_args_list] == b.sync_cmds()


def test_actor_added_to_write_commands_only():
    b = BeadsBackend("/tmp", actor="agent-7")
    assert _nodb(b.build_cmd("update", "x-1", "--claim")) == [
        "br", "update", "--claim", "--json", "--actor=agent-7", "--", "x-1",
    ]
    assert _nodb(b.build_cmd("list")) == ["br", "list", "--json"]


def test_no_actor_when_unset():
    assert "--actor" not in BeadsBackend("/tmp").build_cmd("close", "x-1")
