import enum
import json
import os
import shutil
import subprocess
from typing import Any, Dict, List


class BackendType(enum.Enum):
    BD = "bd"
    BR = "br"


def detect_backend() -> BackendType:
    env = os.environ.get("BEADS_BACKEND", "").strip().lower()
    if env:
        if env == "br" and shutil.which("br"):
            return BackendType.BR
        if env == "bd" and shutil.which("bd"):
            return BackendType.BD
        if shutil.which(env):
            return BackendType(env)

    if shutil.which("br"):
        return BackendType.BR
    if shutil.which("bd"):
        return BackendType.BD

    raise FileNotFoundError(
        "No beads CLI found. Install br (Rust, recommended): cargo install --git https://github.com/Dicklesworthstone/beads_rust "
        "or bd (Go): go install github.com/steveyegge/beads/cmd/bd@latest"
    )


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
    def __init__(
        self, backend_type: BackendType, working_dir: str, timeout: float = 30.0
    ):
        self.backend_type = backend_type
        self.binary = backend_type.value
        self.working_dir = working_dir
        self.timeout = timeout

    def translate_sync(self) -> List[List[str]]:
        """Translate sync to backend-specific commands.

        BD: dolt pull + dolt push (Dolt version control)
        BR: sync --flush-only (export DB->JSONL) + sync --import-only (import JSONL->DB)
            br sync requires explicit mode; bare `br sync` fails.
        """
        if self.backend_type == BackendType.BD:
            return [[self.binary, "dolt", "pull"], [self.binary, "dolt", "push"]]
        return [
            [self.binary, "sync", "--flush-only", "--json"],
            [self.binary, "sync", "--import-only", "--json"],
        ]

    def translate_cleanup(self, days: int = 2) -> List[str]:
        """Translate cleanup to backend-specific commands.

        BD: admin cleanup --older-than Nd (age-based issue removal)
        BR: doctor --repair (no age-based cleanup exists; runs diagnostics + repair)
            The days arg is kept for API compat but ignored by br.
        """
        if self.backend_type == BackendType.BD:
            return [
                self.binary,
                "admin",
                "cleanup",
                "--older-than",
                f"{days}d",
                "--json",
            ]
        return [self.binary, "doctor", "--repair", "--json"]

    def translate_doctor(self) -> List[str]:
        """Translate doctor to backend-specific commands.

        BD: doctor --fix
        BR: doctor --repair (br uses --repair, not --fix)
        """
        if self.backend_type == BackendType.BD:
            return [self.binary, "doctor", "--fix", "--json"]
        return [self.binary, "doctor", "--repair", "--json"]

    def do_sync(self) -> Dict[str, Any]:
        """Run all sync commands for this backend. Convenience wrapper."""
        results = []
        for cmd in self.translate_sync():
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

    def run(self, *args: str, timeout: float | None = None) -> Dict[str, Any]:
        t = timeout if timeout is not None else self.timeout
        try:
            cmd = [self.binary, *args]
            # Commands that should auto-append --json for structured output.
            # Both bd and br support --json as a global flag on these commands.
            json_cmds = {
                "list",
                "ready",
                "show",
                "create",
                "doctor",
                "close",
                "update",
                "init",
            }
            if args and args[0] in json_cmds and "--json" not in args:
                cmd.append("--json")

            result = subprocess.run(
                cmd,
                capture_output=True,
                timeout=t,
                cwd=self.working_dir,
            )

            stdout = result.stdout.decode().strip() if result.stdout else ""

            if result.returncode != 0:
                # br >= 0.7 writes structured errors as JSON on stdout.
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

            # br >= 0.7 wraps list output: {"issues": [...], "total": ...}
            if isinstance(data, dict) and isinstance(data.get("issues"), list):
                return data["issues"]
            return data

        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except FileNotFoundError:
            return {"error": f"{self.binary} CLI not found"}
        except Exception as e:
            return {"error": str(e)[:100]}
