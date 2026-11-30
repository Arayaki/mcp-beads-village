"""Thin wrapper around the `br` CLI (beads_rust)."""

import json
import shutil
import subprocess
from typing import Any, Dict, List

BINARY = "br"
INSTALL_HINT = (
    "Install br (beads_rust): "
    "cargo install --git https://github.com/Dicklesworthstone/beads_rust"
)

# Commands that get --json appended for structured output.
JSON_CMDS = {"list", "ready", "show", "create", "doctor", "close", "update", "init"}

# br sync needs an explicit mode; bare `br sync` fails.
SYNC_CMDS = [
    [BINARY, "sync", "--flush-only", "--json"],  # DB -> JSONL
    [BINARY, "sync", "--import-only", "--json"],  # JSONL -> DB
]
# br has no age-based cleanup; doctor --repair is the closest maintenance step.
DOCTOR_CMD = [BINARY, "doctor", "--repair", "--json"]


def require_br() -> str:
    """Return the br path, or raise FileNotFoundError with an install hint."""
    path = shutil.which(BINARY)
    if not path:
        raise FileNotFoundError(f"br CLI not found. {INSTALL_HINT}")
    return path


def _json_error_message(stdout: str) -> str:
    """Extract "CODE: message" from a br JSON error envelope, or ""."""
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return ""
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        code = err.get("code", "")
        message = err.get("message", "")
        return f"{code}: {message}" if code else str(message)
    if isinstance(err, str):
        return err
    return ""


class BeadsBackend:
    """Runs br commands in one workspace."""

    binary = BINARY

    def __init__(self, working_dir: str, timeout: float = 30.0):
        self.working_dir = working_dir
        self.timeout = timeout

    def sync_cmds(self) -> List[List[str]]:
        return [list(c) for c in SYNC_CMDS]

    def doctor_cmd(self) -> List[str]:
        return list(DOCTOR_CMD)

    def do_sync(self) -> Dict[str, Any]:
        """Run flush + import. Never raises."""
        results = []
        for cmd in self.sync_cmds():
            try:
                r = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=self.timeout,
                    cwd=self.working_dir,
                )
                results.append({"cmd": cmd, "ok": r.returncode == 0})
            except Exception:
                results.append({"cmd": cmd, "ok": False})
        return {"ok": 1, "results": results}

    def run(self, *args: str, timeout: float | None = None) -> Any:
        t = timeout if timeout is not None else self.timeout
        try:
            cmd = [self.binary, *args]
            if args and args[0] in JSON_CMDS and "--json" not in args:
                cmd.append("--json")

            result = subprocess.run(
                cmd,
                capture_output=True,
                timeout=t,
                cwd=self.working_dir,
            )

            stdout = result.stdout.decode().strip() if result.stdout else ""

            if result.returncode != 0:
                # br writes structured errors as JSON on stdout.
                msg = _json_error_message(stdout)
                if not msg:
                    msg = result.stderr.decode()[:200] if result.stderr else ""
                return {"error": msg or "command failed"}

            if not stdout:
                return {"ok": 1}

            try:
                data = json.loads(stdout)
            except json.JSONDecodeError:
                return {"output": stdout}

            # br wraps list output: {"issues": [...], "total": ...}
            if isinstance(data, dict) and isinstance(data.get("issues"), list):
                return data["issues"]
            return data

        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except FileNotFoundError:
            return {"error": f"br CLI not found. {INSTALL_HINT}"}
        except Exception as e:
            return {"error": str(e)[:100]}
