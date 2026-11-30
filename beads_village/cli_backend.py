"""Thin wrapper around the `br` CLI (beads_rust).

Every `br` call in the server goes through `BeadsBackend.build_cmd`. That is
the ONE place that decides what argv `br` sees, so the injection guard lives
here and not at each call site:

* Each subcommand has a grammar (`_CMDS`): how many positionals, of what
  kind, and which flags exist and whether they take a value. A flag that is
  not in the grammar is refused. That covers `--db`, `--no-db`, `--actor`,
  `--agent-name` and every other global option (B-2, B-3).
* Output is `br <cmd> <flags...> -- <positionals...>`. Flags go BEFORE `--`
  (tokens after it are positionals even if they look like flags), user
  positionals go after it, so a value can never be parsed as an option.
* Values of value flags are joined (`--status=open`), so a value that starts
  with `-` cannot be read as the next flag.
* Issue ids are checked with `safety.validate_issue_id`; free text with
  `safety.check_text`. `--actor` is always the server's own identity.

Callers keep passing a flat token list (`run("update", id, "--claim")`):
leading non-dash tokens after the command are its positionals.
"""

import json
import os
import shutil
import subprocess
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

from . import safety
from .safety import ArgError

BINARY = "br"
INSTALL_HINT = (
    "Install br (beads_rust), pinned: "
    "cargo install --git https://github.com/Dicklesworthstone/beads_rust.git "
    "--rev ad4212f562ca59864946b8620c1361f0933ee4a8 --locked"
)

# Commands that get --json appended for structured output.
JSON_CMDS = {
    "list",
    "ready",
    "show",
    "create",
    "doctor",
    "close",
    "update",
    "init",
    "scheduler",
    "coordination",
    "sync",
    "delete",
}

# Write commands that record who did it (br audit trail) via --actor.
ACTOR_CMDS = {
    "create",
    "update",
    "close",
    "dep",
    "defer",
    "undefer",
    "coordination",
    "delete",
}

# br sync needs an explicit mode; bare `br sync` fails.
SYNC_MODES = ("--flush-only", "--import-only")  # DB -> JSONL, JSONL -> DB


_ID, _TEXT = "id", "text"


class _Cmd(NamedTuple):
    kind: Optional[str]  # kind of positional: _ID, _TEXT or None
    lo: int  # min positionals
    hi: int  # max positionals
    flags: Dict[str, bool]  # flag -> takes a value


_SNAPSHOT = {"--reservations": True, "--agents": True, "--owner-kind": True}

# The whole surface of `br` this server uses. Anything else is refused.
# --json is accepted everywhere (see build_cmd); --actor is never accepted.
_CMDS: Dict[Tuple[str, ...], _Cmd] = {
    ("init",): _Cmd(None, 0, 0, {"--db": True}),
    ("list",): _Cmd(None, 0, 0, {"--status": True, "--assignee": True, "--limit": True, "--offset": True, "--label": True}),
    ("ready",): _Cmd(None, 0, 0, {"--unassigned": False}),
    ("scheduler",): _Cmd(None, 0, 0, {}),
    ("show",): _Cmd(_ID, 1, 50, {}),
    ("create",): _Cmd(_TEXT, 1, 1, {
        "-t": True, "-p": True, "--description": True, "--labels": True,
        "--acceptance-criteria": True, "--deps": True,
    }),
    ("update",): _Cmd(_ID, 1, 1, {
        "--claim": False, "--design": True, "--append-notes": True,
        "--check-acceptance": True, "--add-acceptance": True, "--add-label": True,
        "--if-unchanged": True,
    }),
    ("close",): _Cmd(_ID, 1, 1, {"--reason": True, "--if-unchanged": True}),
    ("dep", "add"): _Cmd(_ID, 2, 2, {"--type": True}),
    ("defer",): _Cmd(_ID, 1, 50, {"--until": True}),
    ("undefer",): _Cmd(_ID, 1, 50, {}),
    ("delete",): _Cmd(_ID, 1, 50, {"--reason": True}),
    ("graph",): _Cmd(_ID, 0, 1, {"--compact": False, "--all": False}),
    ("search",): _Cmd(_TEXT, 1, 1, {"--status": True, "--label": True, "--limit": True}),
    ("stale",): _Cmd(None, 0, 0, {"--days": True, "--status": True}),
    ("changelog",): _Cmd(None, 0, 0, {"--since": True, "--since-tag": True}),
    ("coordination", "status"): _Cmd(None, 0, 0, dict(_SNAPSHOT)),
    ("coordination", "reclaim"): _Cmd(_ID, 1, 1, {
        **_SNAPSHOT, "--expected-assignee": True, "--if-unchanged": True,
    }),
    ("doctor",): _Cmd(None, 0, 0, {"--repair": False}),
    ("sync",): _Cmd(None, 0, 0, {"--flush-only": False, "--import-only": False}),
}
_GROUPS = {"dep", "coordination"}  # commands whose 2nd token is a subcommand
_MAX_TEXT = 4096

def trusted_path(environ: Dict[str, str] = os.environ) -> str:
    """PATH without relative entries. "" and "." mean the current directory,
    which for a child started with `cwd=<workspace>` is the repo, so a file
    named `br` or `xterm` there would run instead of the real one."""
    return os.pathsep.join(d for d in environ.get("PATH", "").split(os.pathsep) if os.path.isabs(d))


def trusted_env() -> Dict[str, str]:
    """Environment for child processes: ours, with `trusted_path()`."""
    return {**os.environ, "PATH": trusted_path()}


def require_br() -> str:
    """Return the br path, or raise FileNotFoundError with an install hint."""
    path = shutil.which(BINARY, path=trusted_path())
    if not path:
        raise FileNotFoundError(f"br CLI not found. {INSTALL_HINT}")
    return path


def _json_error(stdout: str) -> Optional[dict]:
    """Return br's JSON error object ({"code","message",...}), or None."""
    try:
        data = json.loads(stdout)
    except (json.JSONDecodeError, TypeError):
        return None
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return err
    if isinstance(err, str):
        return {"message": err}
    return None


def _json_error_message(stdout: str) -> str:
    """Extract "CODE: message" from a br JSON error envelope, or ""."""
    err = _json_error(stdout)
    if not err:
        return ""
    code = err.get("code", "")
    message = err.get("message", "")
    return f"{code}: {message}" if code else str(message)


class BeadsBackend:
    """Runs br commands in one workspace."""

    binary = BINARY

    def __init__(
        self, working_dir: str, timeout: float = 30.0, actor: Optional[str] = None
    ):
        self.working_dir = working_dir
        self.timeout = timeout
        # The server's own agent identity. Never taken from a tool argument.
        self.actor = actor

    def workspace_error(self) -> Optional[str]:
        """Why br must not run here, or None.

        br follows `database` and `jsonl_export` in `.beads/metadata.json`. A
        repo can commit that file and point them at another project's DB, so a
        value that resolves outside the `.beads` dir is refused.
        """
        beads = os.environ.get("BEADS_DIR")
        if not beads:
            d = os.path.realpath(self.working_dir or ".")
            while True:
                if os.path.isdir(os.path.join(d, ".beads")):
                    beads = os.path.join(d, ".beads")
                    break
                parent = os.path.dirname(d)
                if parent == d:
                    return None
                d = parent
        meta = safety.load_json_dict(os.path.join(beads, "metadata.json"))
        root = os.path.realpath(beads)
        for key in ("database", "jsonl_export"):
            val = (meta or {}).get(key)
            if val is None:
                continue
            if not isinstance(val, str) or "\x00" in val:
                return f"unsafe .beads/metadata.json: {key} is not a path"
            target = os.path.realpath(os.path.join(root, val))
            if target != root and not target.startswith(root + os.sep):
                return f"unsafe .beads/metadata.json: {key} points outside .beads"
        return None

    def sync_cmds(self) -> List[List[str]]:
        return [self.build_cmd("sync", mode) for mode in SYNC_MODES]

    def doctor_cmd(self, repair: bool = False) -> List[str]:
        """`br doctor` is check-only; `--repair` rebuilds the DB from JSONL."""
        return self.build_cmd("doctor", *(("--repair",) if repair else ()))

    def do_sync(self) -> Dict[str, Any]:
        """Run flush + import. Never raises."""
        results = []
        bad = self.workspace_error()
        for cmd in self.sync_cmds():
            if bad:
                results.append({"cmd": cmd, "ok": False})
                continue
            try:
                r = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=self.timeout,
                    cwd=self.working_dir,
                    env=trusted_env(),
                )
                results.append({"cmd": cmd, "ok": r.returncode == 0})
            except Exception:
                results.append({"cmd": cmd, "ok": False})
        return {"ok": 1, "results": results}

    def build_cmd(self, *args: str) -> List[str]:
        """argv for `br`: `br CMD FLAGS... -- POSITIONALS...`. Raises `ArgError`.

        `args` is `(command, [subcommand], positionals..., flags...)` as the
        callers write it. See the module docstring for the rules.
        """
        toks = list(args)
        for t in toks:
            if not isinstance(t, str) or "\x00" in t or not safety._encodable(t):
                raise ArgError("invalid br argument")
        if not toks:
            raise ArgError("br command required")
        key, i = (toks[0],), 1
        if toks[0] in _GROUPS and len(toks) > 1:
            key, i = (toks[0], toks[1]), 2
        spec = _CMDS.get(key)
        if spec is None:
            raise ArgError("unsupported br command")

        pos: List[str] = []
        while i < len(toks) and not toks[i].startswith("-") and len(pos) < spec.hi:
            pos.append(toks[i])
            i += 1
        if len(pos) < spec.lo:
            raise ArgError("missing br argument")
        pos = [
            safety.validate_issue_id(p)
            if spec.kind == _ID
            else safety.check_text(p, "argument", _MAX_TEXT, 1)
            for p in pos
        ]

        flags: List[str] = []
        want_json = key[0] in JSON_CMDS
        while i < len(toks):
            t = toks[i]
            i += 1
            name, eq, val = t.partition("=") if t.startswith("--") else (t, "", "")
            if name == "--json" and not eq:
                want_json = True
                continue
            takes = spec.flags.get(name)
            if takes is None or not t.startswith("-"):
                raise ArgError("unsupported br argument")
            if not takes:
                if eq:
                    raise ArgError("unsupported br argument")
                flags.append(name)
                continue
            if not eq:
                if i >= len(toks):
                    raise ArgError("missing value for br flag")
                val = toks[i]
                i += 1
            flags.append(f"{name}={val}")

        if want_json:
            flags.append("--json")
        if self.actor and key[0] in ACTOR_CMDS:
            flags.append("--actor=" + safety.check_text(self.actor, "actor", 256, 1))
        cmd = [self.binary, *key, *flags]
        if pos:
            cmd += ["--", *pos]
        return cmd

    def run(
        self,
        *args: str,
        timeout: float | None = None,
        unwrap: bool = True,
        report_nonzero: bool = False,
    ) -> Any:
        """Run br. Returns parsed JSON, or {"error", "code"?} on failure.

        unwrap=True turns br's {"issues": [...], "total": ...} into the list.
        report_nonzero=True returns a JSON report that br prints with a non-zero
        exit code (`br doctor` does when the workspace is degraded) instead of
        an error; a real error envelope is still an error.
        """
        t = timeout if timeout is not None else self.timeout
        try:
            cmd = self.build_cmd(*args)
            bad = self.workspace_error()
            if bad:
                return {"error": bad, "code": "UNSAFE_WORKSPACE"}
            result = subprocess.run(
                cmd,
                capture_output=True,
                timeout=t,
                cwd=self.working_dir,
                env=trusted_env(),
            )

            stdout = result.stdout.decode().strip() if result.stdout else ""

            if result.returncode != 0:
                if report_nonzero:
                    try:
                        report = json.loads(stdout)
                    except json.JSONDecodeError:
                        report = None
                    if isinstance(report, dict) and "error" not in report:
                        return report
                # br writes structured errors as JSON on stdout.
                err = _json_error(stdout)
                msg = _json_error_message(stdout)
                if not msg:
                    msg = result.stderr.decode()[:200] if result.stderr else ""
                out = {"error": msg or "command failed"}
                if err and err.get("code"):
                    out["code"] = err["code"]
                return out

            if not stdout:
                return {"ok": 1}

            try:
                data = json.loads(stdout)
            except json.JSONDecodeError:
                return {"output": stdout}

            # br wraps list output: {"issues": [...], "total": ...}
            if unwrap and isinstance(data, dict) and isinstance(data.get("issues"), list):
                return data["issues"]
            return data

        except ArgError as e:
            return {"error": str(e), "code": "INVALID_ARGUMENT"}
        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except FileNotFoundError:
            return {"error": f"br CLI not found. {INSTALL_HINT}"}
        except Exception as e:
            return {"error": str(e)[:100]}
