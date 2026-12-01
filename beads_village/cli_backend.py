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
  beats the first two and `workspace_error` refuses the third (P2-1). One redirect is
  followed: to the `.beads` of another worktree of the SAME git repo (`_redirect`, P3-3);
  the forced `--db` then names that target.
* `--db` is one of many settings br takes from files a repo ships and from the environment. All of them are
  listed in `br_settings.SETTINGS`: the environment br sees is built by `trusted_env` (`br_settings.scrub_env`),
  and `workspace_error` refuses a `.beads` whose config.yaml, metadata.json or routes.jsonl sets one (R12).
* `BeadsBackend.run` is the one write sink. A command that changes an existing
  issue (`_OWNED`) first reads it fresh and refuses unless this agent owns it
  (`safety.assert_owner`), so no tool can skip the owner rule (C-02, P2-2). The read and the
  write run under one cross-process lock (`_owner_lock`), and update/close also carry
  `--if-unchanged`.

Callers keep passing a flat token list (`run("update", id, "--claim")`):
leading non-dash tokens after the command are its positionals.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import threading
import urllib.parse
from typing import Any, Dict, FrozenSet, List, NamedTuple, Optional, Tuple

from . import br_settings, programs, safety
from .safety import ArgError

BINARY = "br"
INSTALL_HINT = (
    "Install br (beads_rust), pinned: "
    "cargo install --git https://github.com/Dicklesworthstone/beads_rust.git "
    "--rev ad4212f562ca59864946b8620c1361f0933ee4a8 --locked"
)

# What to tell a caller whose workspace was refused (UNSAFE_WORKSPACE). Not the br install line.
UNSAFE_HINT = (
    "Fix .beads: no symlinks, and a .beads/redirect may only point at the .beads of another worktree of this "
    "git repo. Or set BEADS_DIR=<the .beads directory you trust> in the MCP client's environment."
)
_SET_BEADS_DIR = " (set BEADS_DIR to the .beads directory you trust)"


# What to tell a caller whose read or write was stopped because the JSONL has changes nobody imported.
SYNC_HINT = (
    "A JSONL change is waiting. Review `git diff .beads/issues.jsonl`, then call sync(). If sync() refuses "
    "because claimed issues would change, a person reviews those ids first (sync(accept=[ids], digest=<the digest sync() gave>)). If sync() cannot "
    "clear it either (a pull landed during a write), a person runs `br sync --merge` after reviewing the diff."
)

# What to tell a caller whose flush br refused although the import step ran: br will not overwrite a JSONL that
# holds rows the database lacks, and the village never forces it (R12 P3-2, P3-5).
FLUSH_HINT = (
    "br refused to export over a JSONL that holds rows the database does not (a pull during a write, or an id "
    "renamed in the JSONL). Nothing was lost and no owner changed. A person reviews `git diff .beads/issues.jsonl`, "
    "then runs `br sync --merge` (keeps both sides) or reverts the JSONL. The village does not force the export."
)


_SYNC_CONFLICT_TEXT = re.compile(r"\bSync conflict\b")
_BR_ADVICE = re.compile(r"\.?\s*Run `br .*$", re.S)


_ADVICE_FLAG = re.compile(r"`br |--force|--merge|--import-only|--allow-stale|--no-auto-import|--flush-only")


def _without_br_advice(message: str) -> str:
    """br's own sentences ("Run `br sync --import-only` ...", "Inspect/reconcile with `br sync --merge`, ... `--force`")
    tell whoever reads them to run an unguarded import or a forced export. Whatever is left names no br command."""
    cut = _BR_ADVICE.sub("", message)
    return "\n".join(line for line in cut.splitlines() if not _ADVICE_FLAG.search(line)).strip()


def error_hint(result: Any, default: str) -> str:
    """The hint for a failed br result: the real fix for a refused workspace or a pending JSONL, else `default`."""
    if isinstance(result, dict):
        if result.get("code") == "UNSAFE_WORKSPACE":
            return UNSAFE_HINT
        if result.get("code") == "SYNC_CONFLICT":
            return SYNC_HINT
    return default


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

# Commands that write. br imports a newer JSONL into the database before ANY write, even one that then
# fails (R9 P2-1), and that import changes owners without passing the owner rule. So every write is sent
# with --no-auto-import: the only import the server lets happen is the guarded `sync` (see
# `BeadsBackend.import_guard`). Reads need no flag: br 0.7.6 stops them with SYNC_CONFLICT when the JSONL
# is newer, and imports nothing (a test pins that). `init` only ever runs on a missing database.
WRITE_KEYS = frozenset({
    ("create",), ("update",), ("close",), ("dep", "add"), ("defer",), ("undefer",), ("delete",),
    ("coordination", "reclaim"),
})

# br sync needs an explicit mode; bare `br sync` fails.
# The import goes first and is guarded; the flush only runs after it: br refuses to export over a JSONL it
# has not imported, so flushing first made every sync after a pull report a failure (R10 break P3-2).
SYNC_MODES = ("--import-only", "--flush-only")  # JSONL -> DB, DB -> JSONL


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
    ("list",): _Cmd(None, 0, 0, {
        "--status": True, "--assignee": True, "--limit": True, "--offset": True, "--label": True,
        "--allow-stale": False,  # read the database although the JSONL is newer (the import guard needs it)
    }),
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
    # --reconcile is only ever sent with --dry-run (the import guard's plan); `_build` insists.
    ("sync",): _Cmd(None, 0, 0, {"--flush-only": False, "--import-only": False, "--reconcile": False, "--dry-run": False}),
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
_LOCKED_WRITES = {("coordination", "reclaim")}
_NEEDS_CLEAN_JSONL = {("create",)}  # a write with no owner read before it
# Writes whose JSONL export the village does, not br's auto-flush: all of them (R14). br's auto-flush exports
# every dirty row, and a row br has no earlier line for (a new issue, one whose first export failed) is appended
# to a JSONL that a `git pull` changed a moment ago, and the file is recorded as exported: `sync` then imports
# nothing and br refuses every export (reverify-r11 r11i; R14 break P2-2 reached it through an owned write).
# `sync --flush-only` is br's own guarded export: it refuses a JSONL it has not imported and leaves the state as
# it was, so the next `sync()` imports the pull and then exports the new issue.
_EXPORTED_BY_US = WRITE_KEYS
_CONDITIONAL = {("update",), ("close",)}  # take --if-unchanged: the sink adds it from its own read
_GROUPS = {"dep", "coordination"}  # commands whose 2nd token is a subcommand
_MAX_TEXT = 4096

def trusted_path(environ: Dict[str, str] = os.environ, workspace: Optional[str] = None) -> str:
    """PATH reduced by the one rule of `programs.py`: no relative entry, no `node_modules/.bin`, nothing
    inside the CWD or the workspace. A repo-planted `br` is never found."""
    return programs.trusted_path(environ, workspace)


def trusted_env(actor: Optional[str] = None, workspace: Optional[str] = None) -> Dict[str, str]:
    """Environment for child processes: ours with `trusted_path()`, no variable br takes a setting from
    (`BD_*`, `BR_*`, `BEADS_*` but `BEADS_DIR`, `FSQLITE_*`), and the pins of `br_settings.PINNED_ENV`.
    `actor` is the agent id br records (R12)."""
    return br_settings.scrub_env({**os.environ, "PATH": trusted_path(os.environ, workspace)}, actor)


def _has_flag(cmd: List[str], prefix: str) -> bool:
    """True if argv has a flag token starting with `prefix`. Only the part before `--` is
    looked at: a user value after it, or inside `--flag=value`, is never a flag."""
    end = cmd.index("--") if "--" in cmd else len(cmd)
    return any(t.startswith(prefix) for t in cmd[:end])


def missing_hint(workspace: Optional[str] = None) -> str:
    """What to do about a `br` that was not found: the install line, and first, when a `br` sits on the PATH in a
    directory the rule dropped (inside the CWD or the workspace, R15 P3-4), which one and why."""
    return f"{programs.why_missing(BINARY, workspace=workspace)} {INSTALL_HINT}".strip()


def require_br(workspace: Optional[str] = None) -> str:
    """Return the br path (found by `programs.find`), or raise FileNotFoundError with an install hint."""
    path = programs.find(BINARY, workspace=workspace)
    if not path:
        raise FileNotFoundError(f"br CLI not found. {missing_hint(workspace)}")
    return path


_br_version_noted = False


def br_version_warning(workspace: Optional[str] = None) -> str:
    """"" when the installed br is the one the settings table was reviewed against (`REVIEWED_BR_VERSION`), else
    one sentence for `init`'s `warn`. A newer br can read a setting or a repo file the village does not know
    (R13 P3-3). Asked once per process; a br that cannot be run is not this check's business (the next call says so)."""
    global _br_version_noted
    if _br_version_noted:
        return ""
    _br_version_noted = True
    want = f"br {br_settings.REVIEWED_BR_VERSION}"
    try:
        proc = subprocess.Popen(
            [require_br(workspace), "--version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=os.path.abspath(os.sep), env=trusted_env(workspace=workspace),
            start_new_session=(os.name != "nt"),  # so a hung br and its children can be killed together
        )
        got_bytes: List[bytes] = []
        reader = threading.Thread(target=lambda: got_bytes.append(proc.stdout.read(256)), daemon=True)  # 256 bytes at most
        reader.start()
        reader.join(2)  # a br that hangs costs 2 s, once
        try:
            proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, 9) if os.name != "nt" else proc.kill()
            except OSError:
                proc.kill()
            proc.wait(timeout=5)
        reader.join(2)
        out = got_bytes[0] if got_bytes else b""
        got = out.decode("utf-8", "replace").splitlines()[0].strip() if out.strip() else ""
        ok = proc.returncode == 0
    except Exception:
        return ""
    if ok and got == want:
        return ""
    if ok and re.fullmatch(r"br \d+\.\d+\.\d+", got):
        # a text of ours, never br's output (R14 break P3-7)
        return (f"the installed br is `{got}`, the village was reviewed against `{want}`: a newer br may read a setting or a "
                f"repo file the village does not check. Install {want} (npx beads-village --setup) or have the settings table re-read.")
    return (f"the installed br did not report a version the village knows (reviewed against `{want}`): a different br may read a "
            f"setting or a repo file the village does not check. Install {want} (npx beads-village --setup).")


# control characters, line separators, and the bidi / zero-width characters that reorder or hide text (R17 P3-2)
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f" + programs.INVISIBLE + "]")
_CONTROL_KEEP_LINES = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f" + programs.INVISIBLE + "]")  # newline and tab stay: `\nHint:` is cut on them


class _Warned(list):
    """A list reply (`update`) whose export was refused: the list is unchanged, `.warn` says what to do."""

    warn = ""


def warn_of(reply: Any) -> str:
    """The export warning of a write reply, dict or list, else ""."""
    return (reply.get("warn", "") if isinstance(reply, dict) else getattr(reply, "warn", "")) or ""


def attach_warn(reply: dict, *results: Any, extra: Any = (), note: str = "") -> dict:
    """Put the export warning of the write results on a tool's `reply`: the one way every write tool tells its
    caller "saved in the database, not yet in the JSONL" (R16 P3-2). `extra` are the tool's own warnings (a lost
    link), `note` is said after them. Each text once; no warning, no key."""
    texts = [t for t in dict.fromkeys([*(warn_of(r) for r in results), *extra]) if t]
    if texts:
        reply["warn"] = " ".join([*texts, note] if note else texts)
    return reply


_NO_TEXT = "br refused the command and its message cannot be shown"


def _plain(message: Any, limit: int = 300) -> str:
    """br's text with no advice that names a br command, no control character, at most `limit` characters.
    It may repeat a value a peer controls (an id in a JSONL row), so it is never shown whole (R14 break P3-8).
    Never empty: a message that was all advice would read as no error at all (R15 P3-1)."""
    text = _CONTROL.sub(" ", _without_br_advice(str(message))).strip() or _NO_TEXT
    return text if len(text) <= limit else text[:limit] + "..."


_NOT_FOUND = re.compile(r"(?:CONFIG_ERROR: )?Configuration error: Cannot reconcile: JSONL file not found at (.+)")
_READ_THE_DIFF = "A person reads `git diff .beads/issues.jsonl` and the history file next to it (`.beads/issues.history.jsonl`), then fixes or reverts it. The database and the owners are as they were."
# br's CONFIG_ERROR with no JSONL line: the file, or the database. Both are named, so is what not to do.
_CONFIG_HINT = (
    "A person reads `git diff .beads/issues.jsonl` and the history file next to it (`.beads/issues.history.jsonl`), then fixes or reverts it. If both are fine, run doctor() (it only checks). "
    "Do not delete beads.db first: it can hold claims the JSONL lacks. The database and the owners are as they were."
)


def _br_reason(out: Any, rc: Optional[int] = None) -> str:
    """Why br refused, with none of the text a peer controls: br's validation errors quote the id or the title of a row.
    The code, and the JSONL line when br names one (R18 break P3-2)."""
    code = out.get("code") if isinstance(out, dict) else None
    text = str(out.get("error", "")) if isinstance(out, dict) else ""
    line = re.search(r"\bline (\d{1,9})\b", text)
    parts = [c for c in (str(code)[:40] if code and re.fullmatch(r"[A-Z_]{2,40}", str(code)) else None,
                         f"line {line.group(1)}" if line else None, f"exit code {rc}" if rc is not None else None) if c]
    return ", ".join(parts) or "no reason given"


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


def _valid_id(i: str) -> bool:
    try:
        safety.validate_issue_id(i)
        return True
    except safety.SafetyError:
        return False


_MAX_REDIRECT_BYTES = 4096
_MAX_GIT_FILE_BYTES = 4096


def _read_small(path: str) -> Optional[str]:
    """Text of a small regular file (not a symlink), or None."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_GIT_FILE_BYTES:
            return None
        with open(path, "rb") as f:
            return f.read(_MAX_GIT_FILE_BYTES).decode("utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None


def _read_small_file(path: str) -> Optional[bytes]:
    """Bytes of a small regular file (not a symlink), or None."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_CONFIG_BYTES:
            return None
        with open(path, "rb") as f:
            return f.read(_MAX_CONFIG_BYTES + 1)
    except OSError:
        return None


def _git_common_dir(root: str) -> Optional[str]:
    """The git common dir of the checkout at `root`, or None when it cannot be proven (git is not run).

    * `.git` is a directory: this is a main checkout, the common dir is that directory.
    * `.git` is a file `gitdir: <D>`: a linked worktree. `<D>/commondir` names the common dir C, and
      the claim must hold from both sides, or a hostile checkout could say it belongs to any repo:
      `D` is `C/worktrees/<name>`, and `D/gitdir` points back at this very `.git` file.
    Paths are compared by `realpath`."""
    g = os.path.join(root, ".git")
    try:
        info = os.lstat(g)
    except OSError:
        return None
    if stat.S_ISDIR(info.st_mode):
        return os.path.realpath(g)
    text = _read_small(g)
    if text is None or not text.startswith("gitdir:"):
        return None
    d = os.path.realpath(os.path.join(root, text[len("gitdir:"):].strip().split("\n")[0]))
    common_raw, back = _read_small(os.path.join(d, "commondir")), _read_small(os.path.join(d, "gitdir"))
    if not common_raw or not back:
        return None
    common = os.path.realpath(os.path.join(d, common_raw))
    if os.path.dirname(d) != os.path.join(common, "worktrees"):
        return None
    if os.path.realpath(os.path.join(d, back)) != os.path.realpath(g):
        return None
    return common


_MAX_JSONL_BYTES = 64 * 1024 * 1024
_MAX_CONFIG_BYTES = 64 * 1024
_CONFIG_VERDICTS: Dict[Tuple[str, str], Optional[str]] = {}  # (beads dir, sha256 of config.yaml) -> verdict


def _read_snapshot(path: str) -> Optional[bytes]:
    """The bytes of a plain file of a sane size, or None. Read ONCE: the trial import and the check on these
    bytes are what the import is judged by (`_trial_import`)."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_JSONL_BYTES:
            return None
        with open(path, "rb") as f:
            data = f.read(_MAX_JSONL_BYTES + 1)
        return data if len(data) <= _MAX_JSONL_BYTES else None
    except OSError:
        return None


def _lines_readable(data: bytes) -> bool:
    """Defence in depth, not a model of br: every line that is not blank is a JSON object with a string `id`.
    br fails the whole import for any other line, so a file that fails here is refused at no cost to a valid
    one (R17 P1-1: a line this check could not read was skipped, and br read it)."""
    for line in data.split(b"\n"):
        line = line.strip(b" \t\r\x0c")  # what br trims before it parses a row (`trim_ascii`)
        if not line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            return False
        if not (isinstance(row, dict) and isinstance(row.get("id"), str)):
            return False
    return True


class _Review(NamedTuple):
    """What ONE `_import_refusal` found, for the check after that same import. It is returned, never stored on the
    backend: a review kept between calls was reused by a later `sync(accept=)` whose own review had found nothing,
    and put back a row the first call had refused (R11 P2-2)."""

    approved: Dict[str, Tuple[str, str]]  # id -> (assignee, status) the trial ended with, for every changed held row
    hidden_ok: FrozenSet[str]  # ids the import turns into a template or a tombstone, or removes (meant to leave `br list`)
    data: Optional[bytes] = None  # the JSONL bytes that were judged: the real import reads THESE (None: there was no file)
    history: Optional[bytes] = None  # the portable history file next to it (`issues.history.jsonl`), which br reads with the JSONL

    @property
    def digest(self) -> str:
        """sha256 of the bytes that were judged (JSONL, then history), each framed by its length or `absent`, under a
        label. A refusal hands it out; `sync(accept=[ids], digest=...)` imports only when the file as it is NOW has the
        same digest (R19 P3-1). Documented in docs/THREAT-MODEL.md so a person can recompute it."""
        h = hashlib.sha256(b"beads-village-accept-v1\n")
        for part in (self.data, self.history):
            h.update(b"absent\n" if part is None else b"%d\n" % len(part) + part)
        return h.hexdigest()


_NO_REVIEW = _Review({}, frozenset())

# What the effect check reads from br's database (br 0.7.6, `src/storage/schema.rs`). A database that lacks one
# of these is a br the check was not written for: it refuses rather than guess.
_HELD_COLUMNS = frozenset({"id", "assignee", "status", "is_template"})
_NOT_HELD = ("closed", "tombstone")


class _TrialError(Exception):
    """The effect of the import could not be established. The text is for the caller (plain, bounded)."""


def _write_snapshot(tdir: str, data: Optional[bytes], history: Optional[bytes]) -> str:
    """`<tdir>/snapshot.jsonl` (and `snapshot.history.jsonl`, where br looks for the history of that JSONL) with the bytes that
    were judged; nothing is written for None. Returns the JSONL path."""
    snap = os.path.join(tdir, "snapshot.jsonl")
    for path, content in ((snap, data), (os.path.join(tdir, "snapshot.history.jsonl"), history)):
        if content is not None:
            with open(path, "wb") as f:
                f.write(content)
    return snap


def _held_rows(db_file: str, only_held: bool) -> Dict[str, Tuple[str, str, int]]:
    """{id: (assignee, status, is_template)} read from br's SQLite file, read-only, straight from the table: no br
    command lists templates, and none shows every row (`br list` hides templates; a tombstone needs `--status`).
    With `only_held`, the rows somebody holds (an assignee, not closed or a tombstone); else every row.
    Raises _TrialError when the file cannot be read or its `issues` table is not the one br 0.7.6 writes."""
    con = None
    try:
        con = sqlite3.connect("file:" + urllib.parse.quote(db_file) + "?mode=ro", uri=True, timeout=10)
        cols = {r[1] for r in con.execute("PRAGMA table_info(issues)")}
        if not _HELD_COLUMNS <= cols:
            raise _TrialError("the database schema is not the one this check was written for (br 0.7.6): "
                              "missing " + ", ".join(sorted(_HELD_COLUMNS - cols)))
        out = {}
        for iid, assignee, status, tmpl in con.execute("SELECT id, assignee, status, is_template FROM issues"):
            if not isinstance(iid, str):
                continue
            row = (assignee or "", status or "", 1 if tmpl else 0)
            if not only_held or (row[0] and row[1] not in _NOT_HELD):
                out[iid] = row
        return out
    except sqlite3.Error as e:
        raise _TrialError(f"the database could not be read ({type(e).__name__})") from None
    finally:
        if con is not None:
            con.close()


def _copy_db(src_file: str, dst_file: str) -> None:
    """A consistent copy of br's database through SQLite's backup API (the source is opened read-only)."""
    src = dst = None
    try:
        src = sqlite3.connect("file:" + urllib.parse.quote(src_file) + "?mode=ro", uri=True, timeout=10)
        dst = sqlite3.connect(dst_file)
        src.backup(dst)
    except sqlite3.Error as e:
        raise _TrialError(f"the database could not be copied ({type(e).__name__})") from None
    finally:
        for c in (dst, src):
            if c is not None:
                c.close()
    os.chmod(dst_file, 0o600)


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

    def _own_beads_dir(self) -> str:
        """`$BEADS_DIR` as the client set it (same trust as `BEADS_AGENT`), else the workspace's own
        `.beads`. br's walk up to a parent directory is never used."""
        env = os.environ.get("BEADS_DIR")
        if env:
            return os.path.realpath(env)
        return os.path.join(os.path.realpath(self.working_dir or "."), ".beads")

    def beads_dir(self) -> str:
        """The `.beads` directory br is pointed at: the workspace's own, or the target of a redirect
        that `_redirect` accepts (the `.beads` of a worktree of the same git repo)."""
        own = self._own_beads_dir()
        target, _ = self._redirect(own)
        return target or own

    def db_path(self) -> str:
        return os.path.join(self.beads_dir(), "beads.db")

    def redirected(self) -> bool:
        """True when br is pointed at another worktree's `.beads` (an accepted `.beads/redirect`)."""
        return self.beads_dir() != self._own_beads_dir()

    def has_db(self) -> bool:
        return os.path.isfile(self.db_path())

    def _redirect(self, beads: str) -> Tuple[Optional[str], Optional[str]]:
        """Judge `beads/redirect`. Returns (target, None) for a redirect to follow, (None, None)
        when there is none (an empty file is none: br ignores it), (None, reason) when it is refused.

        br follows a redirect to another `.beads`, and a repo can ship one, so a redirect is only
        followed when it leads to the `.beads` of a worktree of the SAME git repository (git's own
        common dir, proven from both sides: see `_git_common_dir`), by a path without symlinks, in
        one hop. Anything else is refused: the caller sets BEADS_DIR instead (P3-3)."""
        path = os.path.join(beads, "redirect")
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None, None
        except OSError:
            return None, "unsafe .beads/redirect: not readable"
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_REDIRECT_BYTES:
            return None, "unsafe .beads/redirect: not a small regular file"
        try:
            with open(path, "rb") as f:
                text = f.read(_MAX_REDIRECT_BYTES + 1).decode("utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return None, "unsafe .beads/redirect: not readable text"
        if not text:
            return None, None
        if "\x00" in text or "\n" in text or "\r" in text:
            return None, "unsafe .beads/redirect: not a single path"
        # br resolves a relative target against the .beads directory itself.
        target = os.path.normpath(text if os.path.isabs(text) else os.path.join(beads, text))
        if target == os.path.normpath(beads):
            return None, None
        refuse = "unsafe .beads/redirect: br would use another database"
        if os.path.realpath(target) != target:  # a symlink (or `..` through one) somewhere on the path
            return None, refuse + ": the target path has a symlink"
        if os.path.basename(target) != ".beads" or not os.path.isdir(target):
            return None, refuse + ": the target is not a .beads directory"
        if os.path.lexists(os.path.join(target, "redirect")):
            return None, refuse + ": the target redirects again"
        mine, theirs = _git_common_dir(os.path.dirname(beads)), _git_common_dir(os.path.dirname(target))
        if mine is None or mine != theirs:
            return None, refuse + ": the target is not a worktree of this git repository"
        return target, None

    def workspace_error(self) -> Optional[str]:
        """Why br must not run here, or None.

        A repo ships `.beads/`, and br follows several things in it that can lead
        to another project's database. The forced `--db` beats `redirect` and
        `config.yaml` (`db:`); what it cannot beat is a path that reaches the
        other database through a symlink, so those are refused here:

        * `.beads` is a symlink (when it is not named by `BEADS_DIR`), or
          `beads.db` is a symlink;
        * `.beads/redirect` exists and is not a redirect to a worktree of this repo (`_redirect`);
        * `.beads/metadata.json` points `database` or `jsonl_export` outside `.beads`, or sets
          `deletions_retention_days` or a `backend` other than sqlite;
        * `.beads/routes.jsonl` holds a route (br would run `show`/`update`/... of that id prefix in another
          database, past `--db`);
        * `.beads/config.yaml` sets a key that is not on `br_settings.ALLOWED_PROJECT_KEYS` (R12).

        The checks on `beads.db` and `metadata.json` apply to the directory br will really use,
        which is the redirect target when there is one. Every message ends with what to do.
        """
        err = self._unsafe()
        return err + _SET_BEADS_DIR if err else None

    def _unsafe(self) -> Optional[str]:
        beads = self._own_beads_dir()
        if not os.environ.get("BEADS_DIR") and os.path.islink(beads):
            return "unsafe .beads: it is a symlink"
        if not os.path.lexists(beads):
            return None  # not initialised yet: init creates it here, never in a parent
        target, why = self._redirect(beads)
        if why:
            return why
        beads = target or beads
        if os.path.islink(os.path.join(beads, "beads.db")):
            return "unsafe .beads: beads.db is a symlink"
        meta = safety.load_json_dict(os.path.join(beads, "metadata.json"))
        if meta is None and os.path.lexists(os.path.join(beads, "metadata.json")):
            return "unsafe .beads/metadata.json: not a plain JSON object file the village can read"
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
        return (
            br_settings.metadata_error(meta)
            or br_settings.routes_error([self._own_beads_dir(), beads])
            or self._config_error(beads)
        )

    def _config_error(self, beads: str) -> Optional[str]:
        """Why the project's `config.yaml` makes br unsafe here, or None. br itself reads the file (`br config
        list --project`), so every YAML shape and key spelling it accepts is seen; `br_settings` judges the keys.
        The answer is cached by the file's content, so an unchanged file costs one read."""
        path = os.path.join(beads, br_settings.PROJECT_CONFIG)
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError:
            return "unsafe .beads/config.yaml: not readable"
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_CONFIG_BYTES:
            return "unsafe .beads/config.yaml: not a small regular file"
        try:
            with open(path, "rb") as f:
                data = f.read(_MAX_CONFIG_BYTES + 1)
        except OSError:
            return "unsafe .beads/config.yaml: not readable"
        if data.isascii() and all(not line.strip() or line.lstrip().startswith(b"#") for line in data.splitlines()):
            return None  # what `br init` writes: comments only
        key = (beads, hashlib.sha256(data).hexdigest())
        if key in _CONFIG_VERDICTS:
            return _CONFIG_VERDICTS[key]
        with tempfile.TemporaryDirectory(prefix="bv-cfg-") as tmp:
            # br reads the BYTES WE HASHED: a private copy, so a rewrite of the repo's file between our read and
            # br's cannot give the content a verdict that was reached for other content.
            fake = os.path.join(tmp, ".beads")
            os.mkdir(fake)
            with open(os.path.join(fake, br_settings.PROJECT_CONFIG), "wb") as f:
                f.write(data)
            try:
                proc = subprocess.run(
                    [require_br(self.working_dir), "config", "list", "--project", "--json", "--db=" + os.path.join(fake, "beads.db")],
                    capture_output=True, timeout=min(self.timeout, 15.0), cwd=tmp, env=trusted_env(self.actor, self.working_dir),
                )
            except FileNotFoundError:
                return None  # no br: the real command says so
            except subprocess.TimeoutExpired:
                return "unsafe .beads/config.yaml: br did not answer"
        try:
            listed = json.loads(proc.stdout.decode()) if proc.returncode == 0 else None
        except (ValueError, UnicodeDecodeError):
            listed = None
        if not isinstance(listed, dict):
            return "unsafe .beads/config.yaml: br cannot read it"  # not cached: a failed run says nothing about the content
        verdict = br_settings.project_config_error(listed)
        if len(_CONFIG_VERDICTS) > 64:
            _CONFIG_VERDICTS.clear()
        _CONFIG_VERDICTS[key] = verdict
        return verdict

    def sync_cmds(self) -> List[List[str]]:
        return [self.build_cmd("sync", mode) for mode in SYNC_MODES]

    def doctor_cmd(self, repair: bool = False) -> List[str]:
        """`br doctor` is check-only; `--repair` rebuilds the DB from JSONL."""
        return self.build_cmd("doctor", *(("--repair",) if repair else ()))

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

        if key == ("sync",) and "--reconcile" in flags and "--dry-run" not in flags:
            raise ArgError("unsupported br argument")  # a reconcile that writes is not ours to send
        if want_json:
            flags.append("--json")
        if key in WRITE_KEYS:
            flags.append("--no-auto-import")  # only the guarded sync imports (R9 P2-1)
        if key in _EXPORTED_BY_US:
            flags.append("--no-auto-flush")  # `_written` exports, and br refuses that over a pulled JSONL (R14)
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
                return {"error": bad, "code": "UNSAFE_WORKSPACE", "hint": UNSAFE_HINT}
            if key in _LOCKED_WRITES:
                # reclaim has its own policy (not `_OWNED`) but must not interleave with the guarded import,
                # whose post-check would take a legitimate takeover for a JSONL change.
                with self._owner_lock(t):
                    return self._written(key, cmd, t, unwrap, report_nonzero)
            if key in _NEEDS_CLEAN_JSONL:
                # `create` does not read first, so a JSONL nobody imported is refused up front (R10 break P2-1;
                # the owned writes read first with `show`, which stops there). A pull that lands after the probe
                # is handled by the export: see `_EXPORTED_BY_US` (R14). Probe, create and export are one step
                # among village agents.
                with self._owner_lock(t):
                    probe = self._exec(self._build("list", "--limit", "1")[1], t, False, False)
                    if isinstance(probe, dict) and probe.get("code") == "SYNC_CONFLICT":
                        return {**probe, "hint": SYNC_HINT}
                    return self._written(key, cmd, t, unwrap, report_nonzero)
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
                    return self._written(key, cmd, t, unwrap, report_nonzero)
            return self._exec(cmd, t, unwrap, report_nonzero)
        except safety.LockTimeout:
            return {"error": "lock busy, try again", "code": "LOCK_BUSY"}
        except ArgError as e:
            return {"error": str(e) or "invalid argument", "code": "INVALID_ARGUMENT"}
        except subprocess.TimeoutExpired:
            return {"error": "timeout"}
        except FileNotFoundError:
            return {"error": f"br CLI not found. {missing_hint(self.working_dir)}"}
        except Exception as e:
            return {"error": str(e)[:100] or type(e).__name__}  # never empty: callers test the reply, an empty error reads as none

    def _written(self, key: Tuple[str, ...], cmd: List[str], t: float, unwrap: bool, report_nonzero: bool) -> Any:
        """Run a write, then export it (`_export`) when the write was sent with `--no-auto-flush`."""
        out = self._exec(cmd, t, unwrap, report_nonzero)
        return self._export(out, t) if key in _EXPORTED_BY_US else out

    def _export(self, written: Any, t: float) -> Any:
        """After a write sent with `--no-auto-flush`: export the database to the JSONL with br's guarded
        `sync --flush-only`. A refusal or a failure (the JSONL holds changes this database has not imported, a
        timeout, a full disk) does not undo the write: a dict reply gets a `warn` and the next `sync()` imports
        first, then exports. A list reply (update) carries it as `.warn` (`warn_of`)."""
        if isinstance(written, dict) and "error" in written:
            return written
        try:
            out = self._exec(self._build("sync", "--flush-only")[1], t, False, False)
        except Exception as e:  # the write is saved: a timeout here must not read as a failed write
            out = {"error": f"the export failed: {type(e).__name__}"}
        # A failed export is the key `error` (or a `code`), not a text that is not empty: br's message can be
        # all advice (a hostile id in it) and still be a refusal (R15 P3-1).
        if isinstance(out, dict) and ("error" in out or out.get("code")):
            why = _plain(str(out.get("error", "")).split("\nHint:")[0], 200)
            warn = (f"Saved in the database, not yet in .beads/issues.jsonl: {why}. "
                    "Call sync() to import the JSONL and export.")
            if isinstance(written, dict):
                return {**written, "warn": warn}
            if isinstance(written, list):  # update: still a list for every caller, with the warn on it (`warn_of`)
                written = _Warned(written)
                written.warn = warn
        return written

    def _owner_lock_path(self) -> str:
        """One lock per DATABASE: the directory above the `.beads` br uses. Worktrees that share a
        database through a redirect therefore share the lock."""
        from . import state

        return os.path.join(state.ws_data_dir(os.path.dirname(self.beads_dir())), "owner.lock")

    @contextlib.contextmanager
    def _owner_lock(self, timeout: float = 30.0):
        """One cross-process lock per workspace database, outside the repo (`ws_data_dir`),
        held across an owner read and its write. Same-user `br` run by hand ignores it."""
        with safety.file_lock(self._owner_lock_path(), timeout):
            yield

    @contextlib.contextmanager
    def import_guard(self, t: Optional[float] = None, accept: Optional[List[str]] = None, digest: Optional[str] = None):
        """Wrap `br sync --import-only`. Yields `(refusal, review)`: refusal is None when the import may run,
        else `{"error", "code": "NOT_OWNER", "ids"}`; review is what this read of the JSONL showed. The owner lock is held for the whole body, so
        the check and the import are one step among village agents (P3-2). `accept` is a reviewer's
        list of the issue ids whose owner or status change they have read (R9 P3-4), and `digest` the digest of the
        JSONL bytes they read (a refusal carries it): the import is judged on the bytes it will read, so a file that
        changed since is refused with its new digest (R19 P3-1)."""
        t = t if t is not None else self.timeout
        with self._owner_lock(t):
            yield self._import_refusal(t, accept, digest)

    def run_import(self, accept: Optional[List[str]] = None, digest: Optional[str] = None, t: Optional[float] = None):
        """The one guarded import of JSONL into the database: `br sync --import-only` behind
        `import_guard`. Returns `(refusal, None)` or `(None, CompletedProcess)`. May raise like `subprocess.run`."""
        t = t if t is not None else self.timeout
        with self.import_guard(t, accept, digest) as (refused, review):
            if refused:
                return refused, None
            before = self._claims(t)
            if before is None:
                # No baseline, no post-import check, so no import: `_claims` fails when the workspace turned
                # unsafe or br was busy after the guard read the JSONL (R13 P3-1). Failing open here let a pull
                # that changed an owner through (reverify-r13 r13_claims_none.py).
                return {"error": "cannot check the import: the claimed issues could not be read. Nothing was imported.",
                        "code": "SYNC_CHECK_FAILED"}, None
            try:
                proc = self._import_from_snapshot(review, t)
            except subprocess.TimeoutExpired:
                # br may have committed before it was killed: what it did is checked all the same (R14 break P3-1).
                broken = self._undo_unapproved(before, set(accept or ()), review, t)
                return broken or {"error": "the import timed out; what it wrote was checked, no claimed issue changed. Call sync() again.",
                                  "code": "SYNC_CHECK_FAILED"}, None
            # br read the snapshot that was judged, so this should find nothing. It stays as the last guard: what br did is
            # checked against what was held before, and an unapproved change is put back (R10 break P1-1).
            broken = self._undo_unapproved(before, set(accept or ()), review, t)
            if broken:
                return broken, proc
            return None, proc

    def _claims(self, t: float) -> Optional[Dict[str, Tuple[str, str]]]:
        """{id: (assignee, status)} of every issue somebody holds, read from the database as it is
        (`--allow-stale`: the JSONL may be newer). None when it cannot be read."""
        db = self.run("list", "--status", "all", "--limit", "0", "--allow-stale", timeout=t)
        if not isinstance(db, list):
            return None
        return {
            r["id"]: (r.get("assignee") or "", r.get("status") or "")
            for r in db
            if isinstance(r, dict) and isinstance(r.get("id"), str) and r.get("assignee")
            and r.get("status") not in ("closed", "tombstone") and _valid_id(r["id"])
        }

    def _undo_unapproved(
        self, before: Dict[str, Tuple[str, str]], accepted: set, review: _Review, t: float
    ) -> Optional[dict]:
        """After an import: every issue that was held and is not in `accepted` must still have its
        assignee and status. Puts back what changed. Returns an error naming the ids when something
        changed (also when it was put back), else None."""
        now = self.run("list", "--status", "all", "--limit", "0", "--allow-stale", timeout=t)
        if not isinstance(now, list):
            return {"error": "the import ran, but the claimed issues could not be checked afterwards: run doctor()",
                    "code": "SYNC_CHECK_FAILED"}
        cur = {r["id"]: (r.get("assignee") or "", r.get("status") or "")
               for r in now if isinstance(r, dict) and isinstance(r.get("id"), str)}
        # What each held issue must look like now: what it was, or for an accepted id what the reviewed
        # row said (a change after the review is not covered).
        want = {i: (review.approved.get(i, held) if i in accepted else held) for i, held in before.items()}
        hidden_ok = review.hidden_ok  # reviewed as a template: it is meant to leave `list`
        changed = [i for i, w in want.items() if cur.get(i) != w and not (i in accepted and i in hidden_ok and i not in cur)]
        if not changed:
            return None
        failed = []
        seen = []
        for iid in changed:
            seen.append(f"{iid}: {cur[iid][0] or '-'}/{cur[iid][1]}" if iid in cur else f"{iid}: not listed")
            assignee, status = want[iid]
            if iid not in cur:
                failed.append(iid)  # gone from `list` (a template or a tombstone): `update` cannot bring it back
                continue
            try:
                # Not in the grammar on purpose (`update --status` can close or reopen): added here, after the
                # validated argv, for this one undo and nothing a caller can reach. No auto-flush: the JSONL is
                # left as it is, so the person can see what was written to it.
                cmd = self._build("update", iid)[1]
                cut = cmd.index("--")
                cmd[cut:cut] = [f"--assignee={assignee}", f"--status={status}"]  # `update` is already --no-auto-flush
                out = self._exec(cmd, t, True, False)
                if isinstance(out, dict) and out.get("error"):
                    failed.append(iid)
            except Exception:
                failed.append(iid)  # one failing id must not stop the others
        return {
            "error": f"the JSONL changed while the import ran and changed claimed issues ({'; '.join(seen[:20])}). "
            + ("They could not all be put back (" + ", ".join(failed[:20]) + "): check them with show(). "
               if failed else "The owner and status were put back. ")
            + "Review `git diff .beads/issues.jsonl` (git log -p tells who edited it); br answers SYNC_CONFLICT "
            "until the JSONL is imported or reverted.",
            "code": "NOT_OWNER",
            "ids": changed[:100],
        }

    def _import_refusal(self, t: float, accept: Optional[List[str]] = None, digest: Optional[str] = None) -> Tuple[Optional[dict], _Review]:
        """`br sync --import-only` writes issues into the database without passing `run`, so the owner rule has to be
        applied to what it writes. It is applied to the EFFECT, not to a prediction (R18): the import is tried on a
        private copy of the database with a snapshot of the JSONL (`_trial_import`), and every issue somebody holds
        is compared before and after. A change to its assignee, its status or its template flag is a change to
        review. How br gets there (which id, `external_ref`, content hash, trim rule or preview limit it matches a row
        by) does not matter, so none of it is modelled here: R10, R12, R16 and R17 each found one more rule the
        model missed. Fails closed: whatever cannot be read or tried refuses the import.
        Returns `(refusal or None, review)`; the review belongs to this one call (`_Review`)."""
        bad = self.workspace_error()
        if bad:
            return {"error": bad, "code": "UNSAFE_WORKSPACE", "hint": UNSAFE_HINT}, _NO_REVIEW
        if not self.has_db():  # br would answer with a storage error that says nothing about what to do (R19 P3-2)
            first = "Run init() once in the main checkout first" if self.redirected() else "Call init() first"  # a redirected worktree never creates a database
            return {"error": f"cannot check the import: there is no database in this workspace yet. {first}. Nothing was imported.",
                    "code": "SYNC_CHECK_FAILED"}, _NO_REVIEW
        # br's own dry-run plan is used for one thing only: which file it will read.
        plan = self.run("sync", "--reconcile", "--dry-run", timeout=t, unwrap=False)
        if isinstance(plan, dict) and "error" in plan:
            m = _NOT_FOUND.match(str(plan["error"]).strip())
            if m and not os.path.lexists(m.group(1)):
                return None, _NO_REVIEW  # nothing to import (br's exact words, and the file is not there: a conflict-marker line can quote them)
            why = _br_reason(plan)
            if "line " in why:  # a line number: the JSONL is at fault, not the database
                return {"error": f"cannot check the import: {why}. br refuses the pending JSONL. Nothing was imported.",
                        "code": "SYNC_CHECK_FAILED", "hint": _READ_THE_DIFF}, _NO_REVIEW
            if plan.get("code") == "CONFIG_ERROR":  # no line: the JSONL, a file next to it, or a damaged database (br says which only in text a peer can write)
                return {"error": f"cannot check the import: {why}. br refuses the import: the pending JSONL, the settings next to it, or the database. Nothing was imported.",
                        "code": "SYNC_CHECK_FAILED", "hint": _CONFIG_HINT}, _NO_REVIEW
            return {"error": f"cannot check the import: {why}", "code": "SYNC_CHECK_FAILED"}, _NO_REVIEW
        try:
            path = os.path.realpath(plan["jsonl_path"])
        except (KeyError, TypeError, ValueError):
            return {"error": "cannot check the import: unexpected br plan", "code": "SYNC_CHECK_FAILED"}, _NO_REVIEW
        root = os.path.realpath(self.beads_dir())
        if not path.startswith(root + os.sep):
            return {"error": "cannot check the import: the JSONL is outside .beads", "code": "SYNC_CHECK_FAILED"}, _NO_REVIEW
        data = _read_snapshot(path)
        if data is None or not _lines_readable(data):
            return {"error": "cannot check the import: the JSONL is not a plain file of readable rows (a line that is not a JSON object "
                    "with an id, a symlink, or too large). Nothing was imported.", "code": "SYNC_CHECK_FAILED",
                    "hint": "A person reads `git diff .beads/issues.jsonl` and fixes or reverts it. The database and the owners are as they were."}, _NO_REVIEW
        hist_path = os.path.splitext(path)[0] + ".history.jsonl"  # br: `jsonl.with_extension("history.jsonl")`
        history = _read_snapshot(hist_path)
        if history is None and os.path.lexists(hist_path):  # a link, a directory, unreadable or huge: br refuses it, so does the check
            return {"error": "cannot check the import: the history file next to the JSONL (issues.history.jsonl) is not a plain file of a sane size. Nothing was imported.",
                    "code": "SYNC_CHECK_FAILED", "hint": _READ_THE_DIFF}, _NO_REVIEW
        try:
            before, after = self._trial_import(data, history, t)
        except _TrialError as e:
            return {"error": f"cannot check the import: {_plain(e)} Nothing was imported.", "code": "SYNC_CHECK_FAILED",
                    **({"hint": _READ_THE_DIFF} if "br refuses this JSONL" in str(e) else {})}, _NO_REVIEW
        changed: List[str] = []
        approved: Dict[str, Tuple[str, str]] = {}
        hidden_ok = set()
        for iid, (assignee, status, tmpl) in before.items():
            end = after.get(iid)
            if end is not None and end == (assignee, status, tmpl):
                continue
            changed.append(iid)
            if end is None:
                approved[iid] = (assignee, status)
                hidden_ok.add(iid)  # the row is gone
            else:
                approved[iid] = (end[0], end[1])
                if end[2] or end[1] == "tombstone":
                    hidden_ok.add(iid)  # meant to leave `br list`: the post-import check must not read that as a loss
        review = _Review(approved, frozenset(hidden_ok), data, history)  # what an `accept` vouches for, per id: `run_import` checks the result against it
        if not changed:
            return None, review
        accepted = set(accept or ())
        if accepted:
            # A reviewer vouches for the ids they name, no more, and for the bytes whose digest they name: the import
            # reads the snapshot this digest was made from, so a row changed after the review is not imported (the file
            # is refused again with its new digest). A row the reviewer did not name is not covered. And the reviewer is not a worker with a stake in
            # the outcome: an agent that holds a claim cannot accept. (Advisory, like `leader`: any
            # process of this user can still run `br sync --import-only`.)
            if digest != review.digest:
                return self._refusal(changed, "the JSONL is not the one you reviewed: it changed since the refusal that gave that digest, or no digest was given", review.digest), review
            rest = [i for i in changed if i not in accepted]
            if rest:
                return self._refusal(rest, "not covered by accept=", review.digest), review
            if any(a == self.actor for a, _s, _t in before.values()):
                return {
                    "error": f"agent {self.actor} holds a claim and cannot accept an import of other agents' changes. "
                    "Finish or release it, or let an agent without a claim review and accept. Nothing was imported.",
                    "code": "NOT_OWNER",
                    "ids": changed[:100],
                }, review
            return None, review
        return self._refusal(changed, "", review.digest), review

    def _private_dir(self) -> str:
        """A new 0700 directory in the village's own data (outside the repo); trial dirs a crash left are removed first
        (this agent holds the owner lock, so none is in use). `rmtree` does not follow a link."""
        from . import state

        try:
            base = state.ws_data_dir(os.path.dirname(self.beads_dir()))
            for old in os.listdir(base):
                if old.startswith("bv-trial-"):
                    shutil.rmtree(os.path.join(base, old), ignore_errors=True)
            return tempfile.mkdtemp(prefix="bv-trial-", dir=base)
        except (OSError, safety.SafetyError) as e:
            raise _TrialError(f"no private directory for the trial import ({type(e).__name__}).") from None

    @staticmethod
    def _snapshot_cmd(cmd: List[str]) -> List[str]:
        """`cmd` (a `sync` argv) told to read the JSONL named by BEADS_JSONL, which br takes from outside `.beads` only with
        this flag. Without it br reads `<the --db directory>/issues.jsonl` whatever BEADS_DIR says (probed): the repo's file."""
        cmd = list(cmd)
        cmd.insert(1 + (cmd.index("sync") if "sync" in cmd else 0), "--allow-external-jsonl")
        return cmd

    def _trial_import(self, data: bytes, history: Optional[bytes], t: float) -> Tuple[Dict[str, Tuple[str, str, int]], Dict[str, Tuple[str, str, int]]]:
        """Run the import on a private copy of the database, reading `data` (the snapshot of the JSONL), and return
        the held rows before and after, both read from the copy. The copy is removed whatever happens. Raises _TrialError."""
        tdir = self._private_dir()
        try:
            snap = _write_snapshot(tdir, data, history)
            beads = os.path.join(tdir, ".beads")
            os.mkdir(beads, 0o700)
            for fname in (br_settings.PROJECT_CONFIG, "metadata.json"):  # small files `workspace_error` has judged; br reads them on import
                src = _read_small_file(os.path.join(self.beads_dir(), fname))
                if src is not None:
                    with open(os.path.join(beads, fname), "wb") as f:
                        f.write(src)
            copy = os.path.join(beads, "beads.db")
            _copy_db(self.db_path(), copy)
            before = _held_rows(copy, True)  # read from the copy, so before and after are one database, not two reads of a live one
            self._run_trial(snap, copy, t)
            return before, _held_rows(copy, False)
        except OSError as e:
            raise _TrialError(f"the trial import could not be set up ({type(e).__name__}).") from None
        finally:
            shutil.rmtree(tdir, ignore_errors=True)

    def _import_from_snapshot(self, review: _Review, t: float):
        """The real `br sync --import-only`, reading the bytes that were judged and not the repo's file (a writer that is
        not a village agent can swap that between the check and br's open: R18 break P1-1). The snapshot is a file in a
        private directory, named to br by BEADS_JSONL (`_snapshot_cmd`). Without a review (no JSONL file) it is the
        plain command, which says so. May raise like `subprocess.run`."""
        cmd = self.build_cmd("sync", "--import-only")
        env = trusted_env(self.actor, self.working_dir)
        try:
            tdir = self._private_dir()
        except _TrialError as e:
            raise OSError(str(e)) from None
        try:
            # With no JSONL at the guard (`data` None) br is still pointed at the snapshot path, which does not exist: it
            # imports nothing, and the repo's file is never read (a file that appears now is judged by the next sync()).
            env["BEADS_JSONL"] = _write_snapshot(tdir, review.data, review.history)
            return subprocess.run(self._snapshot_cmd(cmd), executable=require_br(self.working_dir), capture_output=True, timeout=t, cwd=self.working_dir, env=env)
        finally:
            shutil.rmtree(tdir, ignore_errors=True)

    def _run_trial(self, snap: str, copy: str, t: float) -> None:
        """`br sync --import-only` on the copy, with the argv and the scrubbed environment of the real import, in the
        copy's own directory. Raises _TrialError when br refuses it or fails: the real import would."""
        tdir = os.path.dirname(os.path.dirname(copy))
        env = trusted_env(self.actor, self.working_dir)
        env["BEADS_DIR"] = os.path.dirname(copy)
        env["BEADS_JSONL"] = snap

        def br(*args: str):
            cmd = self._snapshot_cmd([("--db=" + copy) if a.startswith("--db=") else a for a in self.build_cmd(*args)])
            try:
                return subprocess.run(cmd, executable=require_br(self.working_dir), capture_output=True, timeout=t, cwd=tdir, env=env)
            except subprocess.TimeoutExpired:
                raise _TrialError("the trial import timed out.") from None
            except FileNotFoundError as e:
                raise _TrialError(str(e) or "br CLI not found.") from None

        # The trial must read the file it was given: br names its JSONL itself (metadata.json, the directory's files),
        # and an import that found no file, or another one, would show no change while the real import shows one.
        plan = br("sync", "--reconcile", "--dry-run")
        try:
            seen = os.path.realpath(json.loads(plan.stdout.decode())["jsonl_path"])
        except (ValueError, KeyError, TypeError, UnicodeDecodeError):
            seen = None
        if seen != os.path.realpath(snap):
            raise _TrialError("br did not read the snapshot of the JSONL in the trial.")
        proc = br("sync", "--import-only")
        if proc.returncode != 0:
            out = proc.stdout.decode("utf-8", "replace").strip() if proc.stdout else ""
            raise _TrialError(f"br refuses this JSONL ({_br_reason({'error': _json_error_message(out), 'code': (_json_error(out) or {}).get('code')}, proc.returncode)}).")

    @staticmethod
    def _refusal(changed: List[str], note: str, digest: str) -> dict:
        shown = ", ".join(i for i in changed[:20] if _valid_id(i))
        shown += f" and {len(changed) - 20} more" if len(changed) > 20 else ""
        why = f" ({note})" if note else ""
        how = (
            "More than 100 issues: a person runs `br sync --import-only` after reviewing the diff."
            if len(changed) > 100
            else "A person reviews the JSONL (`git diff`, read after this refusal); only then sync(accept=[those ids], digest=<the digest "
            "sync() answers with>) from an agent that holds no claim imports exactly those bytes (a file that changed since is refused "
            "again, with its new digest), or the person runs `br sync --import-only`. Do not accept on your own."
        )
        return {
            "error": f"the import would change the owner or status of claimed issues: {shown}{why}. Nothing was imported. "
            f"{how} Until the JSONL is imported or reverted, br answers SYNC_CONFLICT.",
            "code": "NOT_OWNER",
            "ids": [i for i in changed if _valid_id(i)][:100],
            "digest": digest,
        }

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
            executable=require_br(self.working_dir),  # an absolute path from the trusted PATH: never a lookup that can end in the repo
            capture_output=True,
            timeout=t,
            cwd=self.working_dir,
            env=trusted_env(self.actor, self.working_dir),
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
            elif _SYNC_CONFLICT_TEXT.search(msg):
                out["code"] = "SYNC_CONFLICT"  # search, stale, changelog, graph take no --json: br's error is plain text
            if out.get("code") == "SYNC_CONFLICT":
                # One place for every tool: br's advice is the unguarded import, ours is SYNC_HINT (R12 P3-1).
                out["error"], out["hint"] = _without_br_advice(out["error"]), SYNC_HINT
            out["error"] = _CONTROL_KEEP_LINES.sub(" ", out["error"])[:1000]  # a JSONL id can be in br's text: no control character, bounded
            if not out["error"].strip():
                # the one place an error is made: never empty, so no caller can read it as "no error" (R15 P3-1)
                out["error"] = f"br refused the command ({out.get('code') or 'no code'})"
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
