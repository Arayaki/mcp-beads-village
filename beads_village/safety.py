"""Shared safety primitives. One module, pure functions, no tool imports.

Everything that touches an untrusted value (a tool argument, a file in the
repo, a name that becomes a path or a `br` argv token) goes through here, so
one input gets one behaviour no matter which tool or lane handles it.
Read docs/THREAT-MODEL.md first: these guard against a confused agent, hostile
repo files and hostile message text. They are NOT a boundary against another
process running as the same OS user.

Conventions
- Every error raised here is a `SafetyError`. Its message is built by this
  module from fixed text and schema names only, never from the offending value,
  so it is safe to return to the agent. `scrub()` turns anything else into a
  fixed string.
- Nothing here reads `beads_village.state`. Callers pass values in.
- Validators return the checked value so they can be used inline.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import stat
import tempfile
import time
from datetime import datetime
from typing import Any, Callable, Iterable, Iterator, List, Mapping, Optional, Tuple

__all__ = [
    "SafetyError", "ArgError", "UnsafePath", "NotOwner", "LockTimeout",
    "ID_PATTERN", "TEAM_PATTERN", "AGENT_PATTERN",
    "validate_team", "validate_agent", "validate_issue_id",
    "ws_roots", "resolve_ws", "private_dir", "open_private", "write_atomic",
    "file_lock", "argv_arg", "argv_ids",
    "req_str", "opt_str", "opt_int", "opt_bool", "opt_str_list", "as_int", "check_text",
    "load_json_dict", "parse_ts", "skip_bad", "assert_owner", "scrub",
]


# ---------------------------------------------------------------- errors

class SafetyError(Exception):
    """Base. `str(e)` is safe to show to the agent."""


class ArgError(SafetyError):
    """A tool argument is missing, mistyped or out of range (JSON-RPC -32602)."""


class UnsafePath(SafetyError):
    """A path is a symlink, escapes its root, is not ours, or is not a regular file."""


class NotOwner(SafetyError):
    """The issue is claimed by another agent."""


class LockTimeout(SafetyError):
    """`file_lock` could not get the lock before its deadline. Retry later."""


# ---------------------------------------------------------------- names and ids

# Patterns are matched with fullmatch (implicitly anchored). The same strings go
# into the tool schemas in tools/__init__.py, so the schema and the runtime
# check cannot drift apart.
_NO_DOTDOT = r"(?!.*\.\.)"
TEAM_PATTERN = _NO_DOTDOT + r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
AGENT_PATTERN = _NO_DOTDOT + r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,63}"
# br ids: prefix-hash, optional ".N" children (br-42.1, mcp-beads-village-x1y).
ID_PATTERN = _NO_DOTDOT + r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}"
ROLE_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}"  # init/assign `role`, registry entries

_TEAM_RE = re.compile(TEAM_PATTERN)
_AGENT_RE = re.compile(AGENT_PATTERN)
_ID_RE = re.compile(ID_PATTERN)

MAX_IDS = 50


def _name(v: Any, rx: "re.Pattern[str]", what: str) -> str:
    # fullmatch, so a trailing newline cannot ride along on `$`.
    if not isinstance(v, str) or not rx.fullmatch(v):
        raise ArgError(f"invalid {what}")
    return v


def validate_team(s: Any) -> str:
    """Team names become directory names: 1-64 of [A-Za-z0-9._-], no leading
    dot or dash, no `..`. Rejects `/`, `\\`, NUL, spaces, absolute paths."""
    return _name(s, _TEAM_RE, "team name")


def validate_agent(s: Any) -> str:
    """Agent ids become file names and `--actor` values. Same rules as a team
    name, plus `@` and `+` (e.g. `claude@host`). Not allowed: spaces, `/`, `:`."""
    return _name(s, _AGENT_RE, "agent id")


def validate_issue_id(s: Any) -> str:
    """br issue id: starts with a letter or digit (so it can never be a flag),
    then [A-Za-z0-9._-], at most 64 chars, no `..` (an id may end up in a file name)."""
    return _name(s, _ID_RE, "issue id")


# ---------------------------------------------------------------- argv

def _encodable(v: str) -> bool:
    """False for a lone surrogate: `.encode()`, argv and SQLite would crash on it."""
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def argv_arg(v: Any, name: str = "argument", max_len: int = 1024) -> str:
    """A user value that becomes ONE positional token for `br`/`bv`.

    Must be a non-empty str, no NUL, no leading `-` (so it can never be parsed
    as a flag such as `--db=...`), at most `max_len` chars. This is the primary
    guard; `cli_backend` adds `--` as a second one (spike: br 0.7.6 honours `--`
    on show, update, close, defer, undefer, graph and dep).
    """
    if not isinstance(v, str) or not v or len(v) > max_len or "\x00" in v or not _encodable(v):
        raise ArgError(f"invalid {name}")
    if v.startswith("-"):
        raise ArgError(f"invalid {name}: must not start with '-'")
    return v


def argv_ids(v: Any, name: str = "ids", max_items: int = MAX_IDS) -> List[str]:
    """A non-empty list of valid issue ids (each via `validate_issue_id`)."""
    if not isinstance(v, (list, tuple)) or not v or len(v) > max_items:
        raise ArgError(f"{name} must be a list of 1-{max_items} issue ids")
    return [validate_issue_id(x) for x in v]


# ---------------------------------------------------------------- typed arguments

def check_text(v: Any, name: str, max_len: int, min_len: int = 0) -> str:
    """str, no NUL, valid Unicode (a lone surrogate would crash `.encode()`
    later), `min_len <= len <= max_len`."""
    if not isinstance(v, str) or not (min_len <= len(v) <= max_len) or "\x00" in v:
        raise ArgError(f"{name} must be text of {min_len}-{max_len} chars without NUL")
    if not _encodable(v):
        raise ArgError(f"{name} is not valid Unicode")
    return v


def req_str(args: Mapping, key: str, max: int = 1000, min: int = 1) -> str:
    """Required string argument. Missing, None or non-str is an error."""
    v = args.get(key)
    if v is None:
        raise ArgError(f"{key} is required")
    return check_text(v, key, max, min)


def opt_str(args: Mapping, key: str, default: Optional[str] = None, max: int = 1000) -> Optional[str]:
    """Optional string argument. Missing or None gives `default`."""
    v = args.get(key)
    if v is None:
        return default
    return check_text(v, key, max)


_INT_STR = re.compile(r"[+-]?[0-9]{1,18}", re.ASCII)


def as_int(v: Any, name: str) -> int:
    """Strict integer. Accepts: int (not bool), a float with an integral value
    (JSON `5.0`), a numeric string like "10" (some clients send ints as text;
    documented compat). Rejects bool, None, "1e3", " 5", NaN, inf, huge values."""
    if isinstance(v, bool):
        raise ArgError(f"{name} must be an integer")
    if isinstance(v, int):
        out = v
    elif isinstance(v, float):
        if not math.isfinite(v) or v != int(v):
            raise ArgError(f"{name} must be an integer")
        out = int(v)
    elif isinstance(v, str) and _INT_STR.fullmatch(v):
        out = int(v)
    else:
        raise ArgError(f"{name} must be an integer")
    if abs(out) > 2**53:
        raise ArgError(f"{name} is out of range")
    return out


def opt_int(args: Mapping, key: str, lo: int, hi: int, default: Optional[int] = None) -> Optional[int]:
    """Optional integer in [lo, hi]. Missing or None gives `default`.
    Out of range is an error, never a silent clamp."""
    v = args.get(key)
    if v is None:
        return default
    n = as_int(v, key)
    if not lo <= n <= hi:
        raise ArgError(f"{key} must be between {lo} and {hi}")
    return n


def opt_bool(args: Mapping, key: str, default: bool = False) -> bool:
    """Optional boolean. Only JSON true/false. The string "false" (truthy in
    Python) and 0/1 are errors."""
    v = args.get(key)
    if v is None:
        return default
    if not isinstance(v, bool):
        raise ArgError(f"{key} must be true or false")
    return v


def opt_str_list(args: Mapping, key: str, max_items: int = 50, max_len: int = 1000) -> List[str]:
    """Optional list of strings. Missing or None gives []. A bare string is an
    error (it used to be split per character)."""
    v = args.get(key)
    if v is None:
        return []
    if not isinstance(v, list) or len(v) > max_items:
        raise ArgError(f"{key} must be a list of at most {max_items} strings")
    return [check_text(x, f"{key} item", max_len) for x in v]


# ---------------------------------------------------------------- workspace

def ws_roots(startup_ws: str, environ: Mapping[str, str] = os.environ) -> Tuple[List[str], bool]:
    """Allowed workspace roots and the escape hatch, from the environment.

    roots = the startup workspace + every path in BEADS_ALLOWED_WS (os.pathsep
    separated), made absolute. allow_any = BEADS_ALLOW_ANY_WS == "1" (documented escape hatch
    for current multi-workspace users). Pure: pass `os.environ` or a dict.
    """
    roots = [startup_ws] if startup_ws else []
    extra = environ.get("BEADS_ALLOWED_WS", "")
    roots += [p for p in extra.split(os.pathsep) if p]
    # absolute now: a relative root would mean a different directory after a chdir
    roots = [os.path.abspath(r) for r in roots if "\x00" not in r and _encodable(r)]
    return roots, environ.get("BEADS_ALLOW_ANY_WS") == "1"


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives, or a mix of absolute and relative
        return False


def resolve_ws(path: Any, roots: Iterable[str], allow_any: bool = False) -> str:
    """Validate a workspace path from a tool argument. Never mutates anything.

    Returns the realpath. Raises ArgError when `path` is not a str, has NUL,
    does not exist, is not a directory, or (unless `allow_any`) is not equal to
    or inside one of `roots` after both are resolved with realpath (so `..` and
    symlinks cannot step out). Relative paths resolve against the process cwd.
    The caller must change state only after this returns.
    """
    if not isinstance(path, str) or not path or "\x00" in path or len(path) > 4096 or not _encodable(path):
        raise ArgError("invalid workspace path")
    real = os.path.realpath(path)
    if not os.path.isdir(real):
        raise ArgError("workspace not found")
    if allow_any:
        return real
    for r in roots:
        if isinstance(r, str) and r and _inside(real, os.path.realpath(r)):
            return real
    raise ArgError("workspace is outside the allowed roots (set BEADS_ALLOWED_WS to add one)")


# ---------------------------------------------------------------- private files

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_O_NONBLOCK = getattr(os, "O_NONBLOCK", 0)  # a FIFO in the repo must not hang open()
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_BINARY = getattr(os, "O_BINARY", 0)
_EUID = os.geteuid() if hasattr(os, "geteuid") else None


def _ours(st: os.stat_result) -> bool:
    return _EUID is None or st.st_uid == _EUID


def _clean_path(path: Any, what: str = "path") -> str:
    """A path for the file helpers: str, no NUL, encodable, no `..` component.
    `..` is refused because the checks below normalise it away while the OS
    would resolve it through a symlink, so the checked path and the used path
    could differ."""
    if not isinstance(path, str) or not path or "\x00" in path or not _encodable(path):
        raise UnsafePath(f"invalid {what}")
    if os.pardir in path.replace("\\", "/").split("/"):
        raise UnsafePath(f"{what} must not contain '..'")
    return path


def private_dir(path: str, *, under: str) -> str:
    """Create/validate a 0700 directory `path` that sits inside `under`.

    - `path` must be `under` or below it (lexically) and contain no `..`,
      else UnsafePath. `under` itself is not checked, created or chmod'ed.
    - Every component below `under` must be a real directory, never a symlink
      (checked with lstat/O_NOFOLLOW, so `.mail -> /elsewhere` is refused).
    - Missing components are created 0700. Every component below `under` must
      be owned by the current user and is chmod'ed to 0700 if looser (existing
      deployments are tightened on open, not only on create).
    `under` itself may be a symlink or live anywhere; only what is below it is
    checked. Returns `path`. Raises UnsafePath or OSError.
    """
    base = os.path.normpath(_clean_path(under, "root"))
    target = os.path.normpath(_clean_path(path))
    try:
        rel = os.path.relpath(target, base)
    except ValueError:  # different drives on Windows
        raise UnsafePath("path escapes its root") from None
    if rel == os.pardir or rel.startswith(os.pardir + os.sep) or os.path.isabs(rel):
        raise UnsafePath("path escapes its root")
    cur = base
    for part in ([] if rel == os.curdir else rel.split(os.sep)):
        cur = os.path.join(cur, part)
        try:
            os.mkdir(cur, 0o700)
        except FileExistsError:
            pass
        # O_NOFOLLOW makes a symlink fail here; fstat then checks the real thing.
        try:
            fd = os.open(cur, os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
        except OSError as e:
            if e.errno in _symlink_errnos():
                raise UnsafePath("refusing a symlink or non-directory in the path") from None
            raise
        try:
            st = os.fstat(fd)
            if not stat.S_ISDIR(st.st_mode) or not _ours(st):
                raise UnsafePath("directory is not a plain directory owned by the current user")
            if (st.st_mode & 0o077) and hasattr(os, "fchmod"):
                os.fchmod(fd, 0o700)
        finally:
            os.close(fd)
    return path


def open_private(path: str, flags: int, mode: int = 0o600) -> int:
    """`os.open` that refuses symlinks and non-regular files. Returns an fd.

    Adds O_NOFOLLOW, O_CLOEXEC and O_NONBLOCK (so a FIFO cannot block the
    server). Only the LAST path component is checked for symlinks: build the
    directory with `private_dir` first. For private data files only: it chmods a
    looser file you own down to `mode` (an exec bit would be dropped), and it
    refuses a file with more than one hard link. New files get `mode` (default
    0600); O_TRUNC truncates only after the checks. An existing file owned by the
    current user that is looser than `mode` is tightened with fchmod. Raises
    UnsafePath for a symlink, a FIFO/device/dir, or a file owned by someone
    else; other OS errors (ENOENT, EACCES) propagate as OSError.
    """
    # O_TRUNC is applied only after the checks below: truncating first would
    # already have destroyed a file that turns out not to be ours.
    truncate = bool(flags & os.O_TRUNC)
    path = _clean_path(path)
    try:
        fd = os.open(path, (flags & ~os.O_TRUNC) | _O_NOFOLLOW | _O_CLOEXEC | _O_NONBLOCK | _O_BINARY, mode)
    except OSError as e:
        if e.errno in _symlink_errnos():
            raise UnsafePath("refusing to open a symlink") from None
        raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or not _ours(st) or st.st_nlink > 1:
            raise UnsafePath("not a plain regular file owned by the current user")
        if (st.st_mode & 0o777) & ~mode and hasattr(os, "fchmod"):
            os.fchmod(fd, (st.st_mode & 0o777) & mode)
        if truncate:
            os.ftruncate(fd, 0)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _symlink_errnos() -> Tuple[int, ...]:
    import errno
    # ELOOP: Linux/macOS O_NOFOLLOW on a symlink. EMLINK: FreeBSD.
    # ENOTDIR: Linux O_DIRECTORY|O_NOFOLLOW on a symlink, or a file where a dir should be.
    return (errno.ELOOP, getattr(errno, "EMLINK", errno.ELOOP), errno.ENOTDIR)


def write_atomic(path: str, data: "bytes | str", mode: int = 0o600) -> None:
    """Write `data` to `path` so readers see the old or the new file, never half.

    Temp file in the same directory (created O_EXCL, 0600), fsync, then
    os.replace. If `path` is a symlink the link is replaced, not followed.
    Directories above the last component are not checked: use `private_dir`.
    The temp file is removed on any failure.
    """
    path = _clean_path(path)
    if isinstance(data, str):
        data = data.encode("utf-8")
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if hasattr(os, "chmod"):
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def file_lock(path: str, timeout: float = 10.0) -> Iterator[None]:
    """Cross-process exclusive lock on `path` (a lock file we create 0600).

    POSIX: flock(LOCK_EX|LOCK_NB). Windows: msvcrt.locking(LK_NBLCK) on byte 0.
    Both are retried every 10-50 ms until `timeout` seconds, then LockTimeout.
    That deadline is ours, so Windows has no 10 s cliff (msvcrt's blocking
    LK_LOCK gives up after ~10 s and raises). Held only while the `with` body
    runs. Not reentrant: taking it twice in one process on two descriptors
    deadlocks until timeout. The lock file is never deleted (deleting races).
    Keep the body short: it blocks the server's single event loop.
    shortcut: the Windows branch is untested here (no Windows host), verify before relying on it.
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 <= timeout <= 600:
        raise ArgError("lock timeout must be 0-600 seconds")
    fd = open_private(path, os.O_RDWR | os.O_CREAT, 0o600)
    deadline = time.monotonic() + max(0.0, timeout)
    delay = 0.01
    try:
        while True:
            try:
                _try_lock(fd)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LockTimeout("lock busy, try again") from None
                time.sleep(delay)
                delay = min(delay * 2, 0.05)
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


try:  # POSIX
    import fcntl

    def _try_lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)

except ImportError:  # Windows
    import msvcrt

    def _try_lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        with contextlib.suppress(OSError):
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


# ---------------------------------------------------------------- untrusted files

def _reject_constant(name: str) -> None:
    raise ValueError(name)  # NaN / Infinity / -Infinity are not JSON


def _finite(text: str) -> float:
    f = float(text)
    if not math.isfinite(f):
        raise ValueError(text)  # 1e999 parses to inf
    return f


def _all_text_ok(data: Any) -> bool:
    """No lone surrogate in any string or key (json accepts "\\ud800")."""
    stack = [data]
    while stack:
        x = stack.pop()
        if isinstance(x, str):
            if not _encodable(x):
                return False
        elif isinstance(x, dict):
            stack.extend(x.keys())
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return True


def load_json_dict(path: str, max_bytes: int = 1 << 20) -> Optional[dict]:
    """Read a JSON object from an untrusted file. Returns None on ANY problem
    (missing, symlink, FIFO, not ours, too big, bad UTF-8, bad JSON, NaN/Infinity/1e999,
    lone surrogate, nesting too deep, not an object). Never raises. Size is checked on the open descriptor,
    so a file that grows after the check is still capped at `max_bytes`."""
    try:
        fd = open_private(path, os.O_RDONLY)
        try:
            if os.fstat(fd).st_size > max_bytes:
                return None
            with os.fdopen(fd, "rb", closefd=False) as f:
                raw = f.read(max_bytes + 1)
        finally:
            os.close(fd)
        if len(raw) > max_bytes:
            return None
        data = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant, parse_float=_finite)
        if not _all_text_ok(data):
            return None
    except Exception:  # includes RecursionError, MemoryError, ValueError, OSError, UnsafePath
        return None
    return data if isinstance(data, dict) else None


def parse_ts(v: Any, clamp_future: bool = False, now: Optional[datetime] = None) -> Optional[datetime]:
    """Untrusted timestamp -> naive LOCAL datetime, or None.

    "Naive local" is the format every writer in this repo uses
    (`datetime.now().isoformat()`), so the result compares directly with
    `datetime.now()`. Accepts ISO-8601 strings (naive, tz-aware, trailing `Z`)
    and int/float Unix seconds. tz-aware values are converted to local time.
    Rejects bool, junk, out-of-range numbers. `clamp_future=True` caps a value
    later than `now` to `now` (use it for `last_seen`, a forged far-future
    heartbeat must not look alive forever; do NOT use it for `expires`).
    """
    out: Optional[datetime] = None
    try:
        if isinstance(v, bool):
            return None
        if isinstance(v, (int, float)):
            if not math.isfinite(v) or v < 0:  # a negative epoch is forged, not a heartbeat
                return None
            out = datetime.fromtimestamp(v)  # local naive
        elif isinstance(v, str) and 0 < len(v) <= 64:
            s = v.strip()
            if s[-1:] in ("Z", "z"):
                s = s[:-1] + "+00:00"
            out = datetime.fromisoformat(s)
            if out.tzinfo is not None:
                out = out.astimezone().replace(tzinfo=None)
        else:
            return None
    except (ValueError, OverflowError, OSError):
        return None
    if clamp_future:
        ref = now or datetime.now()
        if ref.tzinfo is not None:
            ref = ref.astimezone().replace(tzinfo=None)
        if out > ref:
            out = ref
    return out


def skip_bad(entries: Any, validator: Callable[[Any], Any]) -> list:
    """Run `validator` over untrusted entries; keep what it returns, drop the
    rest. An entry is dropped when the validator raises anything or returns
    None, so one forged entry cannot take down the whole file. `entries` may be
    a list/iterable, or a Mapping (its values are used). Anything else gives [].
    """
    if isinstance(entries, Mapping):
        entries = list(entries.values())
    elif not isinstance(entries, (list, tuple, set, frozenset)):
        return []
    out = []
    for e in entries:
        try:
            r = validator(e)
        except Exception:
            continue
        if r is not None:
            out.append(r)
    return out


# ---------------------------------------------------------------- identity

def assert_owner(issue: Any, agent: str) -> None:
    """Pure ownership check on a fresh `br show` record.

    Passes when the issue has no assignee, or the assignee equals `agent`.
    Raises NotOwner otherwise, and also when `issue` is not a br issue record
    (a dict with a string `id`; cannot verify, so fail closed). The caller must then write with
    `--if-unchanged <updated_at>` so the check and the write cannot race.
    Same-OS-user processes can still run `br` directly; see THREAT-MODEL.md.
    """
    if not isinstance(issue, dict) or not isinstance(issue.get("id"), str):
        # not a br issue record (e.g. an error payload): cannot verify, fail closed
        raise NotOwner("cannot verify the issue owner")
    owner = issue.get("assignee")
    if owner in (None, ""):
        return
    if not isinstance(owner, str) or owner != agent:
        raise NotOwner("issue is claimed by another agent (use reclaim if it is abandoned)")


# ---------------------------------------------------------------- errors out

def scrub(exc: BaseException) -> str:
    """Text safe to return to the agent for any exception.

    SafetyError: its own message (built from fixed text). Anything else: the
    fixed string "internal error". Paths, SQL, tracebacks and library messages
    never go out; the caller logs the detail server-side.
    """
    if isinstance(exc, SafetyError):
        return str(exc)
    return "internal error"
