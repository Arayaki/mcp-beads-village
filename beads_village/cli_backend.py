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

    if shutil.which("bd"):
        return BackendType.BD
    if shutil.which("br"):
        return BackendType.BR

    raise FileNotFoundError(
        "No beads CLI found. Install bd (Go): go install github.com/steveyegge/beads/cmd/bd@latest "
        "or br (Rust): cargo install beads_rust"
    )


class BeadsBackend:
    def __init__(
        self, backend_type: BackendType, working_dir: str, timeout: float = 30.0
    ):
        self.backend_type = backend_type
        self.binary = backend_type.value
        self.working_dir = working_dir
        self.timeout = timeout

    def translate_sync(self) -> List[List[str]]:
        if self.backend_type == BackendType.BD:
            return [[self.binary, "dolt", "pull"], [self.binary, "dolt", "push"]]
        return [[self.binary, "sync"]]

    def translate_cleanup(self, days: int = 2) -> List[str]:
        return [self.binary, "admin", "cleanup", "--older-than", f"{days}d", "--json"]

    def run(self, *args: str, timeout: float | None = None) -> Dict[str, Any]:
        t = timeout if timeout is not None else self.timeout
        try:
            cmd = [self.binary, *args]
            json_cmds = {
                "list",
                "ready",
                "show",
                "stats",
                "doctor",
                "cleanup",
                "create",
            }
            if args and args[0] in json_cmds and "--json" not in args:
                cmd.append("--json")

            result = subprocess.run(
                cmd,
                capture_output=True,
                timeout=t,
                cwd=self.working_dir,
            )

            if result.returncode != 0:
                stderr = result.stderr.decode()[:200] if result.stderr else ""
                return {"error": stderr or "command failed"}

            stdout = result.stdout.decode().strip() if result.stdout else ""
            if not stdout:
                return {"ok": 1}

            try:
                return json.loads(stdout)
            except json.JSONDecodeError:
                return {"output": stdout}

        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except FileNotFoundError:
            return {"error": f"{self.binary} CLI not found"}
        except Exception as e:
            return {"error": str(e)[:100]}
