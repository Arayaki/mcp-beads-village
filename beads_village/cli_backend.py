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
* `--db` is always ours too: `<workspace>/.beads/beads.db` (or `$BEADS_DIR/beads.db`
  when the client set that variable). A repo cannot point br at another database
  with `.beads/redirect`, `config.yaml` `db:` or a symlinked `.beads`: the flag
  beats the first two and `workspace_error` refuses the third (P2-1).
* `BeadsBackend.run` is the one write sink. A command that changes an existing
  issue (`_OWNED`) first reads it fresh and refuses unless this agent owns it
  (`safety.assert_owner`), so no tool can skip the owner rule (C-02, P2-2). The read and the
  write run under one cross-process lock (`_owner_lock`), and update/close also carry
  `--if-unchanged`.

Callers keep passing a flat token list (`run("update", id, "--claim")`):
leading non-dash tokens after the command are its positionals.
"""

import contextlib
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
    ("init",): _Cmd(None, 0, 0, {}),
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
# Commands that change an existing issue: the positionals (by slice) that must be owned by the
# caller. `dep add A B` changes A only. `coordination reclaim` is the sanctioned takeover and has
# its own policy (--expected-assignee, --if-unchanged), so it is not here. `create` has no
# existing issue. A closed issue has no claim left, so `delete` skips it (cleanup of old closed
# issues is maintenance, not a takeover).
_OWNED: Dict[Tuple[str, ...], slice] = {
    ("update",): slice(None),
    ("close",): slice(None),
    ("defer",): slice(None),
    ("undefer",): slice(None),
    ("delete",): slice(None),
    ("dep", "add"): slice(0, 1),
}
_UNOWNED_OK = {("delete",): frozenset({"closed", "tombstone"})}
_CONDITIONAL = {("update",), ("close",)}  # take --if-unchanged: the sink adds it from its own read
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


def _has_flag(cmd: List[str], prefix: str) -> bool:
    """True if argv has a flag token starting with `prefix`. Only the part before `--` is
    looked at: a user value after it, or inside `--flag=value`, is never a flag."""
    end = cmd.index("--") if "--" in cmd else len(cmd)
    return any(t.startswith(prefix) for t in cmd[:end])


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

    def beads_dir(self) -> str:
        """The `.beads` directory br may use. `BEADS_DIR` is set by the client (the same
        trust as `BEADS_AGENT`), so it is honoured as given. Otherwise it is the
        workspace's own `.beads`: br's walk up to a parent directory is never used."""
        env = os.environ.get("BEADS_DIR")
        if env:
            return os.path.realpath(env)
        return os.path.join(os.path.realpath(self.working_dir or "."), ".beads")

    def db_path(self) -> str:
        return os.path.join(self.beads_dir(), "beads.db")

    def workspace_error(self) -> Optional[str]:
        """Why br must not run here, or None.

        A repo ships `.beads/`, and br follows several things in it that can lead
        to another project's database. The forced `--db` beats `redirect` and
        `config.yaml` (`db:`); what it cannot beat is a path that reaches the
        other database through a symlink, so those are refused here:

        * `.beads` is a symlink (when it is not named by `BEADS_DIR`), or
          `beads.db` is a symlink;
        * `.beads/redirect` exists (any content, a dangling link too);
        * `.beads/metadata.json` points `database` or `jsonl_export` outside `.beads`.
        """
        beads = self.beads_dir()
        if not os.environ.get("BEADS_DIR") and os.path.islink(beads):
            return "unsafe .beads: it is a symlink"
        if not os.path.lexists(beads):
            return None  # not initialised yet: init creates it here, never in a parent
        if os.path.islink(os.path.join(beads, "beads.db")):
            return "unsafe .beads: beads.db is a symlink"
        if os.path.lexists(os.path.join(beads, "redirect")):
            return "unsafe .beads/redirect: br would use another database"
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
        return self._build(*args)[1]

    def _build(self, *args: str) -> Tuple[Tuple[str, ...], List[str], List[str]]:
        """(command key, argv, validated positionals)."""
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
        flags.append("--db=" + self.db_path())  # ours, always; no grammar entry lets a caller set one
        if self.actor and key[0] in ACTOR_CMDS:
            flags.append("--actor=" + safety.check_text(self.actor, "actor", 256, 1))
        cmd = [self.binary, *key, *flags]
        if pos:
            cmd += ["--", *pos]
        return key, cmd, pos

    def run(
        self,
        *args: str,
        timeout: float | None = None,
        unwrap: bool = True,
        report_nonzero: bool = False,
    ) -> Any:
        """Run br. Returns parsed JSON, or {"error", "code"?} on failure.

        This is the one sink for every br call, so the checks that must hold for
        every tool live here: argv grammar (`_build`), a safe workspace, and the
        owner rule for commands that change an existing issue (`_OWNED`).
        A refused owner check returns {"error", "code": "NOT_OWNER"}.

        unwrap=True turns br's {"issues": [...], "total": ...} into the list.
        report_nonzero=True returns a JSON report that br prints with a non-zero
        exit code (`br doctor` does when the workspace is degraded) instead of
        an error; a real error envelope is still an error.
        """
        t = timeout if timeout is not None else self.timeout
        try:
            key, cmd, pos = self._build(*args)
            bad = self.workspace_error()
            if bad:
                return {"error": bad, "code": "UNSAFE_WORKSPACE"}
            guarded = _OWNED.get(key)
            if guarded is not None:
                # Read, check and write as one step among village agents: br has no
                # --if-unchanged for defer, undefer, delete and dep add, so without this lock
                # another agent's claim could land while our write waits for br's own DB lock.
                with self._owner_lock(t):
                    token, err = self._check_owner(key, pos[guarded], t)
                    if err:
                        return err
                    # For update/close the write is also tied to the issue we just checked: br
                    # refuses it if the issue changed since (a caller's own token is kept).
                    if key in _CONDITIONAL and token and not _has_flag(cmd, "--if-unchanged="):
                        cmd = self._build(*args, "--if-unchanged", token)[1]
                    return self._exec(cmd, t, unwrap, report_nonzero)
            return self._exec(cmd, t, unwrap, report_nonzero)
        except safety.LockTimeout:
            return {"error": "lock busy, try again", "code": "LOCK_BUSY"}
        except ArgError as e:
            return {"error": str(e), "code": "INVALID_ARGUMENT"}
        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except FileNotFoundError:
            return {"error": f"br CLI not found. {INSTALL_HINT}"}
        except Exception as e:
            return {"error": str(e)[:100]}

    @contextlib.contextmanager
    def _owner_lock(self, timeout: float = 30.0):
        """One cross-process lock per workspace database, outside the repo (`ws_data_dir`),
        held across an owner read and its write. Same-user `br` run by hand ignores it."""
        from . import state

        path = os.path.join(state.ws_data_dir(self.working_dir), "owner.lock")
        with safety.file_lock(path, timeout):
            yield

    def _check_owner(self, key: Tuple[str, ...], ids: List[str], t: float) -> Tuple[Optional[str], Optional[dict]]:
        """Read `ids` fresh and apply the owner rule. Returns (token, None) when the
        write may go on (token = the issue's `updated_at` when it is a single issue),
        or (None, error). Unreadable or odd records fail closed."""
        ids = list(dict.fromkeys(ids))
        shown = self._exec(self._build("show", *ids)[1], t, True, False)
        if isinstance(shown, dict) and "error" not in shown and "id" in shown:
            shown = [shown]
        if isinstance(shown, dict) and shown.get("error"):
            return None, shown
        records = shown if isinstance(shown, list) else []
        skip = _UNOWNED_OK.get(key, frozenset())
        try:
            if len(records) < len(ids):
                raise safety.NotOwner("cannot verify the issue owner")
            for rec in records:
                if isinstance(rec, dict) and rec.get("status") in skip:
                    continue
                safety.assert_owner(rec, self.actor)
        except safety.NotOwner as e:
            return None, {"error": str(e), "code": "NOT_OWNER"}
        token = records[0].get("updated_at") if len(records) == 1 and isinstance(records[0], dict) else None
        return (token if isinstance(token, str) and token else None), None

    def _exec(self, cmd: List[str], t: float, unwrap: bool, report_nonzero: bool) -> Any:
        """Run an argv that `_build` made and parse the answer. May raise."""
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
