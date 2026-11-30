"""L4: install, launcher, packaging, tracked files (audit D-01..D-11).

Every test here failed on ea1c689 (see the L4 report). Tests that need node
skip when it is missing; none touches the network, the real HOME or real br.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _git(*args):
    return subprocess.run(
        ["git", "-C", str(ROOT), *args], capture_output=True, text=True
    )


needs_git = pytest.mark.skipif(
    shutil.which("git") is None or _git("rev-parse", "--git-dir").returncode != 0,
    reason="needs a git checkout",
)


def _tracked():
    return _git("ls-files").stdout.splitlines()


# --- D-08: no author paths in tracked files -----------------------------------

_ABS_PATH = re.compile(
    r"/home/[A-Za-z0-9_.-]+/|/Users/[A-Za-z0-9_.-]+/|\b[A-Za-z]:[\\/]Working"
)


@needs_git
def test_d08_tracked_config_files_have_no_author_paths():
    names = [
        n
        for n in _tracked()
        if n in {".mcp.json", "run_server.bat", "package.json", "pyproject.toml"}
        or n.startswith(("config/", "bin/"))
    ]
    assert ".mcp.json" in names and "run_server.bat" in names
    bad = [n for n in names if _ABS_PATH.search((ROOT / n).read_text(encoding="utf-8"))]
    assert bad == []


def test_d08_mcp_json_is_portable():
    entry = json.loads((ROOT / ".mcp.json").read_text())["mcpServers"]["beads-village"]
    assert "cwd" not in entry
    assert "BEADS_WS" not in entry.get("env", {})
    # goes through the hardened launcher, not `python -m` from the CWD
    assert entry["command"] == "node"
    assert entry["args"] == ["bin/beads-village.js"]


def test_d08_run_server_bat_is_relative_to_itself():
    bat = (ROOT / "run_server.bat").read_bytes()
    assert b"%~dp0" in bat
    assert b"\r\n" in bat and b"\n" not in bat.replace(b"\r\n", b"")  # CRLF kept


# --- D-09: runtime data is not tracked ---------------------------------------


@needs_git
def test_d09_runtime_data_untracked_but_backlog_kept():
    tracked = _tracked()
    assert ".beads-village/agents.json" not in tracked
    assert not [n for n in tracked if n.startswith(".beads/.br_history/")]
    assert ".beads/issues.jsonl" in tracked  # the repo's real backlog


@needs_git
def test_d09_runtime_data_is_ignored():
    for p in (
        ".beads-village/agents.json",
        ".beads/.br_history/x.jsonl",
        ".claude/settings.local.json",
    ):
        assert _git("check-ignore", "-q", p).returncode == 0, p
    assert _git("check-ignore", "-q", ".beads/issues.jsonl").returncode == 1


# --- D-11: dependency bound ----------------------------------------------------


def test_d11_textual_has_an_upper_bound():
    text = (ROOT / "pyproject.toml").read_text()
    m = re.search(r'"textual([^"]*)"', text)
    assert m and ">=" in m.group(1) and "<" in m.group(1)
