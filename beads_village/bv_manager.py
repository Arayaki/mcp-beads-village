"""
Beads Viewer (bv) Manager - Integration with bv TUI and Robot API

Trust rules (audit B-1, B-8, B-9):
* A `bv` binary is only ever taken from `BEADS_BV` (absolute path) or the
  client's PATH / Go bin dirs. Nothing inside the workspace is executed: a
  repo can commit any file, so `<ws>/.beads-village/bin/bv` is not looked up.
* bv is never downloaded here.
* Every bv argv goes through `build_robot_cmd`; user values are `argv_arg`
  checked and joined to their flag (`--diff-since=X`).
* Terminals are started with argv lists only, never a shell string.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Optional, Dict, Any, List

from . import safety
from . import programs
from .cli_backend import UNSAFE_HINT, BeadsBackend, trusted_env
from .safety import ArgError

BV_ENV = "BEADS_BV"  # absolute path to a bv binary outside the workspace

# Flags bv is run with: flag -> takes a value.
_ROBOT_FLAGS: Dict[str, bool] = {
    "--robot-insights": False,
    "--robot-plan": False,
    "--robot-priority": False,
    "--robot-diff": False,
    "--robot-recipes": False,
    "--limit": True,
    "--diff-since": True,
    "--as-of": True,
    "--recipe": True,
}


def build_robot_cmd(bv: str, args: List[str]) -> List[str]:
    """`[bv, flags...]`. Flags must be in `_ROBOT_FLAGS`; a value flag takes the
    next token, which must be a plain value (no NUL, no leading `-`, so it can
    not become a git option inside bv) and is joined as `--flag=value`.
    Raises `ArgError`."""
    out = [bv]
    toks = list(args)
    i = 0
    while i < len(toks):
        t = toks[i]
        i += 1
        takes = _ROBOT_FLAGS.get(t) if isinstance(t, str) else None
        if takes is None:
            raise ArgError("unsupported bv argument")
        if not takes:
            out.append(t)
            continue
        if i >= len(toks):
            raise ArgError("missing value for bv flag")
        out.append(f"{t}={safety.argv_arg(toks[i], t.lstrip('-'), 256)}")
        i += 1
    return out


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _inside(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def launch_terminal(argv: List[str], cwd: str) -> bool:
    """Run `argv` in a new terminal window. Returns False if none was found.

    No shell is involved on any platform: `argv` and `cwd` are separate
    process arguments, so a quote, `;` or `$(...)` in a path is just a
    character. macOS passes them to AppleScript as `argv` items and lets
    `quoted form of` do the shell quoting there.
    """
    if not isinstance(cwd, str) or not os.path.isabs(cwd) or _CONTROL.search(cwd):
        raise ArgError("invalid working directory")
    # Control characters (^C, CR, ESC) are typed into the pty by macOS Terminal.
    argv = [safety.check_text(a, "argument", 4096, 1) for a in argv]
    if any(_CONTROL.search(a) for a in argv):
        raise ArgError("invalid argument")
    env = trusted_env(workspace=cwd)
    if sys.platform == "win32":
        flag = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)
        subprocess.Popen(argv, cwd=cwd, creationflags=flag, env=env)
        return True
    if sys.platform == "darwin":
        script = (
            "on run argv",
            'tell application "Terminal" to do script '
            '("cd " & quoted form of (item 1 of argv) & " && " & (item 2 of argv))',
            "end run",
        )
        cmd = ["osascript"]
        for line in script:
            cmd += ["-e", line]
        subprocess.Popen(cmd + [cwd, " ".join(shlex.quote(a) for a in argv)], env=env)
        return True
    for term in ("gnome-terminal", "konsole", "alacritty", "kitty", "xfce4-terminal", "xterm"):
        found = programs.find(term, workspace=cwd)
        if not found:
            continue
        if term == "gnome-terminal":
            cmd = [found, f"--working-directory={cwd}", "--", *argv]
        elif term == "xfce4-terminal":
            cmd = [found, "-x", *argv]
        else:
            cmd = [found, "-e", *argv]
        subprocess.Popen(cmd, cwd=cwd, start_new_session=True, env=env)
        return True
    return False


class BvManager:
    """Manages bv binary and provides Robot API + TUI functionality"""

    def __init__(self, workspace: str):
        self.workspace = Path(workspace)
        self._bv_path: Optional[str] = None
        self._tui_process: Optional[subprocess.Popen] = None
        self._available: Optional[bool] = None

    @property
    def is_available(self) -> bool:
        """Check if bv is available"""
        if self._available is None:
            self._available = self.get_bv_path() is not None
        return self._available

    def _is_valid_bv(self, path: str) -> bool:
        """Verify that the path is the real bv binary (Go-based beads_viewer).

        Runs `path --version` from a neutral directory. Only called for paths
        that passed `_candidates` (outside the workspace)."""
        try:
            result = subprocess.run(
                [path, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                cwd=os.path.abspath(os.sep),  # never the workspace
                env=trusted_env(workspace=str(self.workspace)),
            )
            output = result.stdout.strip()
            return result.returncode == 0 and bool(
                re.match(r"bv\s+(v(ersion\s+)?)?\d+\.\d+", output, re.IGNORECASE)
            )
        except Exception:
            return False

    def _trusted(self, path: str) -> bool:
        """Absolute, and the one rule of programs.py allows it: a directory that is not the workspace or the CWD, not a
        node_modules/.bin, after resolving symlinks, and a link there must not lead into the repo (the test `find_all`
        makes for a PATH hit, R15 P3-5)."""
        return os.path.isabs(path) and not _inside(path, str(self.workspace)) and programs.trusted_file(path, str(self.workspace))

    def _candidates(self) -> List[str]:
        """Places a bv binary may come from, best first. None is in the repo."""
        env = os.environ
        name = "bv.exe" if sys.platform == "win32" else "bv"
        found: List[str] = []

        configured = env.get(BV_ENV, "")
        if configured:
            found.append(configured)  # must be absolute, checked below

        # PATH by the one rule of programs.py (no relative entry, no node_modules/.bin, nothing in the CWD or the
        # workspace). One hit per directory, so a bad bv in front does not hide the real one behind it.
        found.extend(programs.find_all("bv", env, str(self.workspace)))

        gopath = env.get("GOPATH", "")
        home = env.get("HOME", env.get("USERPROFILE", ""))
        if gopath:
            found.append(str(Path(gopath) / "bin" / name))
        if home:
            found.append(str(Path(home) / "go" / "bin" / name))
        if sys.platform != "win32":
            found.append("/usr/local/bin/bv")
        return [c for c in found if self._trusted(c)]

    def get_bv_path(self) -> Optional[str]:
        """Path to a validated bv binary, or None."""
        if self._bv_path:
            return self._bv_path
        for candidate in self._candidates():
            if self._is_valid_bv(candidate):
                self._bv_path = candidate
                return candidate
        return None

    def ensure_bv(self) -> Optional[str]:
        """The bv path if one is installed. bv is never downloaded."""
        return self.get_bv_path()

    def get_version(self) -> Optional[str]:
        """Get bv version"""
        bv = self.get_bv_path()
        if not bv:
            return None

        try:
            result = subprocess.run(
                [bv, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
                cwd=os.path.abspath(os.sep),  # never the workspace: `--version` needs nothing from it (R14 break P3-6)
                env=trusted_env(workspace=str(self.workspace)),
            )
            if result.returncode == 0:
                return result.stdout.strip()
        except Exception:
            pass
        return None

    def workspace_error(self) -> Optional[Dict[str, Any]]:
        """The refusal `br` gives for a workspace whose `.beads` points elsewhere (symlink, redirect, a
        setting the village does not allow): bv follows the same files, so it gets the same answer (R14)."""
        bad = BeadsBackend(str(self.workspace)).workspace_error()
        return {"error": bad, "code": "UNSAFE_WORKSPACE", "hint": UNSAFE_HINT} if bad else None

    def run_robot(self, args: List[str], timeout: int = 30) -> Dict[str, Any]:
        """Run bv in robot mode and return parsed JSON"""
        bv = self.get_bv_path()
        if not bv:
            return {
                "error": "bv not available",
                "hint": "Install bv or run ensure_bv()",
            }
        unsafe = self.workspace_error()
        if unsafe:
            return unsafe

        try:
            cmd = build_robot_cmd(bv, args)
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=str(self.workspace),
                env=trusted_env(workspace=str(self.workspace)),
            )

            if result.returncode != 0:
                return {
                    "error": f"bv exited with code {result.returncode}",
                    "stderr": result.stderr,
                }

            # Parse JSON output
            try:
                return json.loads(result.stdout)
            except json.JSONDecodeError:
                return {"error": "Invalid JSON output", "stdout": result.stdout}

        except ArgError as e:
            return {"error": str(e)}
        except subprocess.TimeoutExpired:
            return {"error": f"bv timed out after {timeout}s"}
        except Exception as e:
            return {"error": str(e)}

    # Robot API Methods
    def get_insights(self) -> Dict[str, Any]:
        """Get graph analysis insights (PageRank, Betweenness, cycles, etc.)"""
        return self.run_robot(["--robot-insights"])

    def get_plan(self) -> Dict[str, Any]:
        """Get parallel execution plan with tracks"""
        return self.run_robot(["--robot-plan"])

    def get_priority(self, limit: int = 5) -> Dict[str, Any]:
        """Get priority recommendations based on graph analysis"""
        try:
            n = safety.as_int(limit, "limit")
        except ArgError as e:
            return {"error": str(e)}
        return self.run_robot(["--robot-priority", "--limit", str(n)])

    def get_diff(
        self, since: Optional[str] = None, as_of: Optional[str] = None
    ) -> Dict[str, Any]:
        """Get changes between git revisions"""
        args = ["--robot-diff"]
        if since:
            args.extend(["--diff-since", since])
        if as_of:
            args.extend(["--as-of", as_of])
        return self.run_robot(args)

    def get_recipes(self) -> Dict[str, Any]:
        """Get available filter/sort presets"""
        return self.run_robot(["--robot-recipes"])

    # TUI Methods
    def start_tui(self, recipe: Optional[str] = None) -> Dict[str, Any]:
        """Start TUI in a new terminal window (non-blocking)"""
        bv = self.get_bv_path()
        if not bv:
            return {"error": "bv not available"}
        unsafe = self.workspace_error()
        if unsafe:
            return unsafe

        try:
            argv = build_robot_cmd(bv, ["--recipe", recipe] if recipe else [])
            if not launch_terminal(argv, str(self.workspace)):
                return {"error": "No terminal emulator found"}
            return {"ok": 1, "message": "TUI launched in new terminal"}
        except ArgError as e:
            return {"error": str(e)}
        except Exception as e:
            return {"error": str(e)}

    def stop_tui(self) -> Dict[str, Any]:
        """Stop TUI process if managed"""
        if self._tui_process:
            self._tui_process.terminate()
            self._tui_process = None
            return {"ok": 1, "message": "TUI stopped"}
        return {"ok": 1, "message": "No managed TUI process"}


# Singleton instance per workspace
_managers: Dict[str, BvManager] = {}


def get_bv_manager(workspace: str) -> BvManager:
    """Get or create BvManager for workspace"""
    if workspace not in _managers:
        _managers[workspace] = BvManager(workspace)
    return _managers[workspace]
