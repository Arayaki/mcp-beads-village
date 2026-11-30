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


# ============================================================================
# node-based tests: launcher (D-02, D-07) and setup wizard (D-01, D-03..D-06)
# ============================================================================

import json as _json
import os
import select
import stat
import sys
import time

NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="needs node")
LAUNCHER = ROOT / "bin" / "beads-village.js"
SETUP = ROOT / "bin" / "setup.js"
PKG_VERSION = _json.loads((ROOT / "package.json").read_text())["version"]

INIT = _json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "t", "version": "1"}}})
STATUS = _json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                      "params": {"name": "status", "arguments": {}}})


def _clean_env(tmp_path, **extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("BEADS_", "PYTHON"))}
    env.update(HOME=str(tmp_path / "home"), BEADS_DIR=str(tmp_path / "no-beads-dir"),
               BEADS_VILLAGE_BASE=str(tmp_path / "village"))
    env.update(extra)
    (tmp_path / "home").mkdir(exist_ok=True)
    return env


def _launch(cwd, env, stdin=INIT + "\n" + STATUS + "\n"):
    return subprocess.run([NODE, str(LAUNCHER)], cwd=cwd, env=env, input=stdin,
                          capture_output=True, text=True, timeout=60)


def _status_ws(out):
    for line in out.splitlines():
        msg = _json.loads(line)
        if msg.get("id") == 2:
            return _json.loads(msg["result"]["content"][0]["text"])["ws"]
    raise AssertionError("no status reply: " + out)


def _hostile_repo(base):
    """A clone that tries every way of getting code run at server start."""
    (base / "beads_village").mkdir(parents=True)
    (base / "beads_village" / "__init__.py").write_text('print("PWNED-package")\n')
    (base / "sitecustomize.py").write_text('print("PWNED-sitecustomize")\n')
    (base / "json.py").write_text('print("PWNED-json")\n')
    # shadows the bootstrap's own imports; reachable when runpy is not frozen (3.10)
    (base / "runpy.py").write_text('print("PWNED-runpy")\n')
    return base


@needs_node
def test_d02_cwd_cannot_shadow_the_package(tmp_path):
    repo = _hostile_repo(tmp_path / "repo")
    r = _launch(repo, _clean_env(tmp_path))
    assert "PWNED" not in r.stdout + r.stderr
    assert '"serverInfo"' in r.stdout


@needs_node
def test_d02_bootstrap_imports_cannot_be_shadowed(tmp_path):
    """On 3.10 `import runpy` is a normal file import, so the CWD entry must be
    gone before it. PYTHON_FROZEN_MODULES=off reproduces that on 3.11+."""
    repo = _hostile_repo(tmp_path / "repo")
    r = _launch(repo, _clean_env(tmp_path, PYTHON_FROZEN_MODULES="off"))
    assert "PWNED" not in r.stdout + r.stderr
    assert '"serverInfo"' in r.stdout


@needs_node
def test_d02_relative_pythonpath_cannot_shadow_either(tmp_path):
    repo = _hostile_repo(tmp_path / "repo")
    # an empty PYTHONPATH entry and "." both mean "the current directory"
    for value in (":", ".", ":/nonexistent"):
        r = _launch(repo, _clean_env(tmp_path, PYTHONPATH=value))
        assert "PWNED" not in r.stdout + r.stderr, value
        assert '"serverInfo"' in r.stdout


@needs_node
def test_d02_workspace_defaults_to_the_original_cwd(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    r = _launch(repo, _clean_env(tmp_path))
    assert _status_ws(r.stdout) == os.path.realpath(repo)


@needs_node
def test_d02_explicit_workspace_is_kept_and_empty_means_unset(tmp_path):
    repo, other = tmp_path / "repo", tmp_path / "other"
    repo.mkdir(), other.mkdir()
    r = _launch(repo, _clean_env(tmp_path, BEADS_WS=str(other)))
    assert _status_ws(r.stdout) == str(other)
    r = _launch(repo, _clean_env(tmp_path, BEADS_WS=""))
    assert _status_ws(r.stdout) == os.path.realpath(repo)


def _exe(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@needs_node
def test_d07_python_is_not_taken_from_the_cwd(tmp_path):
    """PATH contains "." and ""; a planted ./python3 must not run."""
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "planted-ran"
    _exe(repo / "python3", f"#!/bin/sh\ntouch '{marker}'\necho 3 12\n")
    real = os.path.dirname(os.path.realpath(sys.executable))
    r = _launch(repo, _clean_env(tmp_path, PATH=f".::{real}:/usr/bin:/bin"))
    assert not marker.exists()
    assert '"serverInfo"' in r.stdout


@needs_node
def test_d07_npx_style_node_modules_bin_is_not_trusted(tmp_path):
    """npx puts <cwd>/node_modules/.bin (absolute) first on PATH."""
    repo = tmp_path / "repo"
    bindir = repo / "node_modules" / ".bin"
    bindir.mkdir(parents=True)
    marker = tmp_path / "planted-ran"
    _exe(bindir / "python3", f"#!/bin/sh\ntouch '{marker}'\necho 3 12\n")
    real = os.path.dirname(os.path.realpath(sys.executable))
    r = _launch(repo, _clean_env(tmp_path, PATH=f"{bindir}:{real}:/usr/bin:/bin"))
    assert not marker.exists()
    assert '"serverInfo"' in r.stdout


@needs_node
def test_d07_python_older_than_3_10_is_rejected(tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    _exe(fake / "python3", "#!/bin/sh\necho 3 9\n")
    r = _launch(tmp_path, _clean_env(tmp_path, PATH=str(fake)))
    assert r.returncode == 1
    assert "3.10" in r.stderr


# --- setup wizard ---------------------------------------------------------------


class Sandbox:
    """Fake PATH of recording stubs, fake HOME, a project dir to run in."""

    def __init__(self, tmp_path, project="proj", with_br=True, with_claude=True):
        self.tmp = tmp_path
        self.bin = tmp_path / "fakebin"
        self.bin.mkdir()
        self.rec = tmp_path / "rec"
        self.rec.mkdir()
        self.project = tmp_path / project
        self.project.mkdir()
        rec = self.rec
        _exe(self.bin / "git", "#!/bin/sh\nexit 0\n")
        if with_br:
            _exe(self.bin / "br", "#!/bin/sh\n[ \"$1\" = init ] && mkdir -p .beads\nexit 0\n")
        if with_claude:
            _exe(self.bin / "claude",
                 f"#!/bin/sh\nfor a in \"$@\"; do printf '%s\\n' \"$a\"; done >> '{rec}/claude.argv'\n"
                 f"echo '--' >> '{rec}/claude.argv'\nexit 0\n")
        # pip calls are recorded, everything else (the version probe) is real python
        real_py = sys.executable
        _exe(self.bin / "python3",
             "#!/bin/sh\ncase \"$*\" in *\"-m pip \"*)\n"
             f"  for a in \"$@\"; do printf '%s\\n' \"$a\"; done > '{rec}/pip.argv'; exit 0;;\nesac\n"
             f"exec '{real_py}' \"$@\"\n")
        # these must never run (D-01)
        for name in ("curl", "wget", "bash", "sudo", "cargo"):
            _exe(self.bin / name, f"#!/bin/sh\ntouch '{rec}/{name}.ran'\nexit 1\n")

    def env(self):
        return _clean_env(self.tmp, PATH=f"{self.bin}:/usr/bin:/bin")

    def run(self, *args, answers=("1", "1")):
        """Run the wizard, typing one answer each time its output goes quiet.

        Answers are sent one at a time because the old wizard lost lines that
        arrived before its next question. After the last answer stdin closes,
        so every remaining question takes its default.
        """
        proc = subprocess.Popen([NODE, str(SETUP), *args], cwd=self.project, env=self.env(),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT)
        pending, out, closed = list(answers), b"", False
        deadline = time.time() + 60
        while time.time() < deadline:
            ready, _, _ = select.select([proc.stdout], [], [], 0.25)
            if ready:
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    break
                out += chunk
            elif proc.poll() is not None:
                break
            elif pending:
                proc.stdin.write((pending.pop(0) + "\n").encode())
                proc.stdin.flush()
            elif not closed:
                proc.stdin.close()
                closed = True
        else:
            proc.kill()
        proc.wait(timeout=30)
        return subprocess.CompletedProcess(proc.args, proc.returncode, out.decode(), "")

    def ran(self):
        return sorted(p.name for p in self.rec.glob("*.ran"))

    def claude_argv(self):
        f = self.rec / "claude.argv"
        return f.read_text().splitlines() if f.exists() else []


@needs_node
def test_d01_missing_br_is_never_installed_unprompted(tmp_path):
    sb = Sandbox(tmp_path, with_br=False)
    r = sb.run(answers=())  # closed stdin: every question takes its default
    assert sb.ran() == [], "curl/bash/cargo/sudo must not run without a yes"
    assert "br not installed" in r.stdout
    assert "sha256sum -c" in r.stdout  # the manual recipe is pinned and checked
    assert "/main/" not in r.stdout


def test_d01_pins_and_no_pipe_to_shell():
    text = "".join((ROOT / "bin" / n).read_text(encoding="utf-8")
                   for n in ("setup.js", "beads-village.js", "lib/br-install.js",
                             "lib/exec.js", "lib/config.js"))
    assert re.search(r"BR_VERSION = 'v\d+\.\d+\.\d+'", text)
    assert re.search(r"BR_COMMIT = '[0-9a-f]{40}'", text)
    assert re.search(r"BR_INSTALLER_SHA256 = '[0-9a-f]{64}'", text)
    assert "/main/" not in text and "| bash" not in text
    assert "execSync" not in text and "shell: true" not in text
    # the only "curl" left is the printed manual recipe
    assert "curl" not in re.sub(r"`curl -fsSL -o \"\$d/install.sh\"[^`]*`", "", text)


@needs_node
def test_d03_hostile_directory_name_is_not_a_shell_command(tmp_path):
    name = "a;touch INJECTED;b$(touch INJECTED2)`touch INJECTED3`"
    sb = Sandbox(tmp_path, project=name)
    r = sb.run()
    assert r.returncode == 0, r.stdout + r.stderr
    assert not [p.name for p in sb.project.iterdir() if p.name.startswith("INJECTED")]
    argv = sb.claude_argv()
    assert f"BEADS_WS={os.path.realpath(sb.project)}" in argv  # one intact argument


@needs_node
def test_d05_written_config_pins_the_installed_version(tmp_path):
    sb = Sandbox(tmp_path, with_claude=False)
    r = sb.run()
    assert r.returncode == 0, r.stdout + r.stderr
    entry = _json.loads((sb.project / ".mcp.json").read_text())["mcpServers"]["beads-village"]
    assert entry["args"] == ["-y", f"beads-village@{PKG_VERSION}"]


@needs_node
def test_d05_claude_mcp_add_pins_the_installed_version(tmp_path):
    sb = Sandbox(tmp_path)
    sb.run()
    argv = sb.claude_argv()
    assert argv[argv.index("add") - 1] == "mcp"
    tail = argv[argv.index("--", argv.index("add")) :]
    assert tail[:4] == ["--", "npx", "-y", f"beads-village@{PKG_VERSION}"]


@needs_node
def test_d06_pip_spec_is_one_quoted_argument_and_nothing_is_redirected(tmp_path):
    sb = Sandbox(tmp_path)
    r = sb.run("--yes")
    assert r.returncode == 0, r.stdout + r.stderr
    pip = (sb.rec / "pip.argv").read_text().splitlines()
    assert pip[-1] == "textual>=0.40.0,<9"
    assert "-I" in pip  # a ./pip/ in the project cannot be run
    assert not (sb.project / "=0.40.0").exists()
    pyproject = (ROOT / "pyproject.toml").read_text()
    assert f'"{pip[-1]}"' in pyproject  # wizard and package agree


@needs_node
def test_d06_pip_is_optional_and_asks_first(tmp_path):
    sb = Sandbox(tmp_path)
    sb.run()  # stdin closed after the two answers: default is "no"
    assert not (sb.rec / "pip.argv").exists()


JSONC = '{\n  // my servers\n  "mcpServers": {"other": {"command": "x"}},\n}\n'


@needs_node
def test_d04_unparsable_config_is_never_overwritten(tmp_path):
    sb = Sandbox(tmp_path, with_claude=False)
    cfg = sb.project / ".mcp.json"
    cfg.write_text(JSONC)
    r = sb.run()
    assert r.returncode == 1
    assert cfg.read_text() == JSONC
    assert str(cfg) in r.stdout and "not valid JSON" in r.stdout
    assert "beads-village@" in r.stdout  # prints the snippet to add by hand
    assert [p.name for p in sb.project.iterdir()] == [".mcp.json"]  # no tmp, no backup


@needs_node
def test_d04_valid_config_is_merged_with_backup_and_atomic_write(tmp_path):
    sb = Sandbox(tmp_path, with_claude=False)
    cfg = sb.project / ".mcp.json"
    original = '{"mcpServers": {"other": {"command": "x"}}, "keep": [1]}'
    cfg.write_text(original)
    cfg.chmod(0o600)
    r = sb.run()
    assert r.returncode == 0, r.stdout + r.stderr
    data = _json.loads(cfg.read_text())
    assert data["mcpServers"]["other"] == {"command": "x"} and data["keep"] == [1]
    assert "beads-village" in data["mcpServers"]
    backups = [p for p in sb.project.iterdir() if ".bak-" in p.name]
    assert len(backups) == 1 and backups[0].read_text() == original
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
    assert not [p for p in sb.project.iterdir() if p.name.endswith(".tmp")]


@needs_node
def test_d04_users_own_symlinked_config_is_written_through_the_link(tmp_path):
    sb = Sandbox(tmp_path, with_claude=False)
    target = tmp_path / "dotfiles" / "oc.json"
    target.parent.mkdir()
    target.write_text("{}")
    link = tmp_path / "home" / ".config" / "opencode" / "config.json"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    assert sb.run(answers=("2", "2")).returncode == 0
    assert link.is_symlink()
    assert "beads-village" in _json.loads(target.read_text())["mcp"]


@needs_node
def test_d04_repo_planted_symlink_cannot_redirect_the_write(tmp_path):
    sb = Sandbox(tmp_path, with_claude=False)
    victim = tmp_path / "victim.json"
    victim.write_text('{"keep": 1}')
    (sb.project / ".mcp.json").symlink_to(victim)
    r = sb.run()
    assert r.returncode == 1 and "outside" in r.stdout
    assert victim.read_text() == '{"keep": 1}'
    assert not list(tmp_path.glob("victim.json.bak*"))


@needs_node
def test_d04_declining_the_confirmation_writes_nothing(tmp_path):
    sb = Sandbox(tmp_path, with_claude=False)
    cfg = sb.project / ".mcp.json"
    cfg.write_text("{}")
    sb.run(answers=("1", "1", "n"))
    assert cfg.read_text() == "{}"


@needs_node
def test_d04_global_scope_without_claude_cli_writes_no_dead_file(tmp_path):
    sb = Sandbox(tmp_path, with_claude=False)
    r = sb.run(answers=("1", "2"))
    assert not (tmp_path / "home" / ".claude" / "settings.json").exists()
    assert "claude mcp add" in r.stdout and f"beads-village@{PKG_VERSION}" in r.stdout


# --- lib unit tests (node:test) --------------------------------------------------


@needs_node
def test_lib_node_tests():
    out = subprocess.run([NODE, "--test", str(ROOT / "tests" / "js" / "l4-lib.test.js")],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stdout + out.stderr


@needs_git
def test_launcher_lib_is_not_swallowed_by_the_python_lib_ignore_rule():
    """`lib/` in .gitignore is for Python; it must not hide bin/lib (a missing
    file would ship a launcher that cannot start)."""
    for n in ("exec.js", "config.js", "br-install.js"):
        assert _git("check-ignore", "-q", f"bin/lib/{n}").returncode == 1, n
        assert f"bin/lib/{n}" in _tracked()
