"""File reservations with shared/exclusive locks, region hints, and auto-notifications.

A reservation is a JSON file `<hash>.json` (exclusive) or `<hash>_<agent hash>.json`
(shared) in `<ws>/.reservations/`. Reservations are advisory and the files are
untrusted input (a repo can ship them): every file goes through `_load_lock`,
which validates it and drops what it cannot trust. All writes and deletes
happen under one `safety.file_lock`, and the file is read again under that
lock before it is deleted. See docs/THREAT-MODEL.md.
"""

import contextlib
import functools
import json
import os
import re
import stat
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Dict, Iterable, List, Optional, Tuple

from .. import safety
from .. import state as _state
from ..agent_registry import get_registry
from ..safety import write_atomic
from ..state import AGENT, S, reservation_dir, mail_db_path, mail_dir
from ..helpers import MAX_PATH_LEN, j, path_hash, path_key, normalize_path

MAX_TTL = 3600  # seconds; the schema says the same
MAX_PATHS_PER_CALL = 50
MAX_LOCKS_PER_AGENT = 100  # active lock files one agent may hold
MAX_WILDCARDS = 8  # `*`, `**`, `?` and `[...]` per pattern
MAX_LOCK_FILES = 1000  # lock-named files read per scan; more means the directory is flooded
MAX_CLEANUP_FILES = 20_000  # release and cleanup look further, so a flood can be cleaned up
LOCK_TIMEOUT = 5.0  # seconds to wait for the lock before "try again"
_MAX_LOCK_BYTES = 32 * 1024  # a written lock is far smaller (<= ~10 KB with 4-byte characters)
_SLACK = 5  # seconds of clock slack when bounding an expiry
ORPHAN_AGE = 600  # seconds: in a flooded directory a lock this old whose agent is not alive is dead

# Legacy names are 12 hex (SHA-1 prefix), current ones 32 hex; shared locks add `_<agent hash>`.
_LOCK_NAME = re.compile(r"[0-9a-f]{12,32}(?:_[0-9a-f]{12,32})?\.json")


class TooManyLocks(safety.SafetyError):
    """An agent reached its quota of active locks, or the directory is flooded."""


def _regions_overlap(region_a: str, region_b: str) -> bool:
    """Simple heuristic: regions overlap if they share keywords or line ranges overlap.

    Non-overlapping examples:
      "auth middleware lines 50-120" vs "routes handler lines 200-300"
      "function parse_args" vs "function validate_input"

    Overlapping: same function name, overlapping line ranges, or ambiguous.
    """
    if not region_a or not region_b:
        return False  # No region info → assume non-overlapping for shared

    a_lower = region_a.lower()
    b_lower = region_b.lower()

    # Extract line ranges if present (e.g., "lines 50-120")
    import re
    range_pattern = r'lines?\s+(\d+)\s*[-–]\s*(\d+)'
    a_ranges = re.findall(range_pattern, a_lower)
    b_ranges = re.findall(range_pattern, b_lower)

    if a_ranges and b_ranges:
        a_start, a_end = int(a_ranges[0][0]), int(a_ranges[0][1])
        b_start, b_end = int(b_ranges[0][0]), int(b_ranges[0][1])
        return a_start <= b_end and b_start <= a_end

    # Extract function/class names (word after "function", "def", "class", "method")
    id_pattern = r'(?:function|def|class|method|module)\s+(\w+)'
    a_ids = set(re.findall(id_pattern, a_lower))
    b_ids = set(re.findall(id_pattern, b_lower))

    if a_ids and b_ids:
        return bool(a_ids & b_ids)  # Overlap if shared identifiers

    # Fallback: check word overlap (excluding common words)
    stop_words = {"the", "a", "an", "in", "on", "at", "to", "for", "of", "and", "or",
                  "lines", "line", "editing", "working", "region"}
    a_words = set(a_lower.split()) - stop_words
    b_words = set(b_lower.split()) - stop_words

    if a_words and b_words:
        overlap = a_words & b_words
        # Significant overlap = more than 50% of smaller set
        return len(overlap) > len(min(a_words, b_words, key=len)) * 0.5

    return False


# ---------------------------------------------------------------- glob matching
#
# `**/` = any directories (or none), `**` = anything, `*` = anything inside one
# segment, `?` = one character inside a segment, `[a-z]` / `[!a-z]` = one
# character inside a segment. A pattern is compiled to a small NFA and run with
# a bit set (Shift-And), so matching costs O(len(text) * wildcards) and never
# backtracks. The old regex translation was exponential on `**?**?...`. A
# pattern that cannot be compiled raises ValueError and is never matched.

_GLOB_CHARS = frozenset("*?[")
_LIT, _ANY, _CLS, _STAR, _GSTAR, _EPS = range(6)


@dataclass(frozen=True)
class _Prog:
    size: int
    skip1: int  # positions that can match nothing: `*`, `**`, and the start of `**/`
    skip3: int  # start of `**/`: the whole `**/` may be absent
    lit: Dict[str, int]  # literal char -> positions that consume it and advance
    any1: int  # `?`: advance on any char but `/`
    star: int  # `*`: stay on any char but `/`
    gstar: int  # `**`: stay on any char
    classes: tuple  # ((position, (negated, chars, ranges)), ...)
    wildcards: int
    # (state set, char) -> next state set, built lazily (a lazy DFA). A text that keeps the
    # automaton in a few state sets, as a long run of one character does, costs one lookup per char.
    memo: Dict[Tuple[int, str], int] = field(default_factory=dict, compare=False, repr=False)


def _parse_class(pattern: str, i: int):
    """`[...]` starting at pattern[i] == '['. Returns (token, next index), or None when unterminated."""
    n, k = len(pattern), i + 1
    neg = k < n and pattern[k] in "!^"
    if neg:
        k += 1
    start = k
    end = pattern.find("]", start + 1)  # a `]` right after `[` or `[!` is a member
    if end == -1:
        return None
    body = pattern[start:end]
    chars, ranges, p = set(), [], 0
    while p < len(body):
        if p + 2 < len(body) and body[p + 1] == "-":
            lo, hi = body[p], body[p + 2]
            if lo > hi:
                raise ValueError("bad character range")
            ranges.append((lo, hi))
            p += 3
        else:
            chars.add(body[p])
            p += 1
    return (neg, frozenset(chars), tuple(ranges)), end + 1


@functools.lru_cache(maxsize=2048)  # >= 2 x MAX_LOCK_FILES: a full directory never thrashes it
def _compile(pattern: str) -> _Prog:
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_PATH_LEN:
        raise ValueError("bad pattern")
    size = skip1 = skip3 = any1 = star = gstar = wild = 0
    lit: Dict[str, int] = {}
    classes = []

    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        bit = 1 << size
        if pattern.startswith("**/", i):
            # `(?:.*/)?` = EPS (enter or skip), GSTAR (any chars), LIT "/"
            skip1 |= bit | (bit << 1)
            skip3 |= bit
            gstar |= bit << 1
            lit["/"] = lit.get("/", 0) | (bit << 2)
            size += 3
            wild += 1
            i += 3
        elif pattern.startswith("**", i):
            skip1 |= bit
            gstar |= bit
            size += 1
            wild += 1
            i += 2
        elif c == "*":
            skip1 |= bit
            star |= bit
            size += 1
            wild += 1
            i += 1
        elif c == "?":
            any1 |= bit
            size += 1
            wild += 1
            i += 1
        elif c == "[" and (parsed := _parse_class(pattern, i)) is not None:
            classes.append((size, parsed[0]))
            size += 1
            wild += 1
            i = parsed[1]
        else:
            lit[c] = lit.get(c, 0) | bit
            size += 1
            i += 1
    if wild > MAX_WILDCARDS:
        raise ValueError("too many wildcards")
    return _Prog(size, skip1, skip3, lit, any1, star, gstar, tuple(classes), wild)


def _step_masks(prog: _Prog, c: str) -> Tuple[int, int]:
    """(positions that consume c and advance, positions that consume c and stay)."""
    adv = prog.lit.get(c, 0)
    stay = prog.gstar
    if c != "/":
        adv |= prog.any1
        stay |= prog.star
        for pos, (neg, chars, ranges) in prog.classes:
            if (c in chars or any(lo <= c <= hi for lo, hi in ranges)) != neg:
                adv |= 1 << pos
    return adv, stay


_MEMO_MAX = 64  # transitions kept per pattern (about 16 KB for a 1000-character pattern)


def _run(prog: _Prog, text: str, states: Optional[int] = None) -> int:
    """Set of NFA states (bit mask) after reading all of `text` (from the start, or from `states`);
    0 means no continuation exists."""

    def close(states: int) -> int:
        while True:
            more = states | ((states & prog.skip1) << 1) | ((states & prog.skip3) << 3)
            if more == states:
                return states
            states = more

    states = close(1) if states is None else states
    memo = prog.memo
    for c in text:
        if not states:
            return 0
        key = (states, c)
        nxt = memo.get(key)
        if nxt is None:
            adv, stay = _step_masks(prog, c)
            nxt = close(((states & adv) << 1) | (states & stay))
            if len(memo) >= _MEMO_MAX:
                memo.clear()
            memo[key] = nxt
        states = nxt
    return states


def glob_match(pattern: str, text: str) -> bool:
    """True if the whole of `text` matches `pattern`. Raises ValueError for an invalid pattern."""
    prog = _compile(pattern)
    return bool((_run(prog, text) >> prog.size) & 1)


def glob_reaches_under(pattern: str, directory: str) -> bool:
    """True if `pattern` can match something inside `directory` (a path below `directory/`)."""
    return _run(_compile(pattern), directory.rstrip("/") + "/") != 0


def glob_overlaps_plain(pattern: str, path: str) -> bool:
    """`glob_match(pattern, path) or glob_reaches_under(pattern, path)` with ONE pass over `path`
    (`path` has no trailing slash)."""
    prog = _compile(pattern)
    states = _run(prog, path)
    return bool((states >> prog.size) & 1) or _run(prog, "/", states) != 0


def validate_pattern(pattern: str) -> None:
    """Raise ValueError when `pattern` cannot be reserved (bad range, too many wildcards, too long)."""
    if _has_glob(pattern):
        _compile(pattern)


def covers_workspace(p: str) -> bool:
    """True for a pattern that is not confined to a directory, so that it can stop every other agent.

    The rule is structural, on the normalized pattern: it must START at a literal directory, or be
    one top-level name. Refused:

    * `.` (the workspace itself);
    * a first segment with a wildcard when more follows (`*/x`, `?/**`, `a*/b`, `[a-z]/c`): it
      reaches into every top-level directory;
    * `**` in the first segment (`**`, `**/x.py`, `**/*.py`, `**[/]*`, `[!x]**`): `**` crosses
      directories, so it can start anywhere.

    Allowed: `src`, `src/**`, `src/**/*.py`, `docs/*/x.md`, and a lone top-level name or glob
    such as `README.md`, `*.md`, `*` (they match top-level names only, never a path below one).
    A pattern like `**/*.py` needs a directory: `src/**/*.py`."""
    p = p.strip("/") or "."
    if p == ".":
        return True
    first, slash, _ = p.partition("/")
    return _has_glob(first) and (bool(slash) or "**" in first)


def _has_glob(p: str) -> bool:
    return any(c in _GLOB_CHARS for c in p)


def _literal_prefix(p: str) -> str:
    """Path part before the first glob char."""
    for i, c in enumerate(p):
        if c in _GLOB_CHARS:
            return p[:i]
    return p


def _may_match(pattern: str, plain: str) -> bool:
    """Cheap necessary condition for `glob_match(pattern, plain)` or `glob_reaches_under(pattern, plain)`:
    the pattern's literal prefix and `plain/` must agree as far as the shorter goes. False means
    no match is possible, so the NFA is not run. (A hostile lock that starts with a wildcard has an
    empty prefix and still costs one NFA run: see THREAT-MODEL known limits.)"""
    _compile(pattern)  # an invalid pattern raises here: the caller treats it as overlapping
    prefix, under = _literal_prefix(pattern), plain + "/"
    return under.startswith(prefix) or prefix.startswith(under)


def paths_overlap(a: str, b: str) -> bool:
    """True if two reserved paths or glob patterns can touch the same file.

    - Same path, or one is a directory that contains the other.
    - A plain path that matches the other's glob, or a directory the glob can match inside.
    - Two globs whose fixed prefixes nest (conservative: may over-report).
    A pattern that cannot be compiled is treated as overlapping (cannot rule it out);
    stored patterns are validated when they are loaded, so this only guards direct callers.
    """
    a, b = path_key(a).rstrip("/"), path_key(b).rstrip("/")
    if a == b or a == "." or b == ".":
        return True
    ga, gb = _has_glob(a), _has_glob(b)
    try:
        if not ga and not gb:
            return a.startswith(b + "/") or b.startswith(a + "/")
        # A plain path is a file or a directory: a glob overlaps it when it matches the path
        # itself or can match something inside it.
        if ga and not gb:
            return _may_match(a, b) and glob_overlaps_plain(a, b)
        if gb and not ga:
            return _may_match(b, a) and glob_overlaps_plain(b, a)
    except ValueError:
        return True
    # A one-segment glob (`*`, `*.md`, `s*`) names top-level entries only, as against a plain path (it never
    # matches `src/a.py`), so it cannot touch a pattern that goes below a directory.
    if ("/" in a) != ("/" in b):
        return False
    pa, pb = _literal_prefix(a), _literal_prefix(b)
    return pa.startswith(pb) or pb.startswith(pa)


# ---------------------------------------------------------------- lock files (untrusted input)


@dataclass
class _Entry:
    name: str
    path: str
    mtime: float
    rec: Optional[dict]  # None: named like a lock but not a usable one


def _clean_record(raw: object, mtime: float, now: datetime) -> Optional[dict]:
    """Validate one lock body. Returns a normalized record, or None.

    `_exp` (datetime) is the effective expiry: the stored one, but never later
    than the file's mtime plus MAX_TTL. A forged `expires` in 2099 therefore
    ends an hour after the file appeared and cleanup can remove it.
    """
    if not isinstance(raw, dict):
        return None
    path, agent = raw.get("path"), raw.get("agent")
    mode = raw.get("mode", "exclusive")
    if not isinstance(path, str) or not isinstance(agent, str) or mode not in ("exclusive", "shared"):
        return None
    if not path or len(path) > MAX_PATH_LEN or not agent or len(agent) > 256:
        return None
    try:
        validate_pattern(path)
    except ValueError:
        return None
    if covers_workspace(path):  # no grant ever had this shape: a forged file that would stop everyone
        return None
    stored = safety.parse_ts(raw.get("expires"))
    if stored is None:
        return None
    try:
        start = datetime.fromtimestamp(min(mtime, time.time()))
    except (ValueError, OverflowError, OSError):  # a pre-epoch or absurd mtime: the file is old
        start = datetime(1970, 1, 1)
    exp = min(stored, start + timedelta(seconds=MAX_TTL + _SLACK))

    def text(key: str) -> str:
        v = raw.get(key)
        return v[:500] if isinstance(v, str) else ""

    return {
        "path": path,
        "agent": agent,
        "reason": text("reason"),
        "mode": mode,
        "region": text("region"),
        "created": text("created"),
        "expires": exp.isoformat(),
        "_exp": exp,
    }


def _scan(limit: int = None) -> Tuple[List[_Entry], bool]:
    """Read every lock-named regular file. Returns (entries, truncated).

    `truncated` is True when the directory holds more than `limit` (default
    MAX_LOCK_FILES) such files, so the list is incomplete. Never raises on bad files.
    """
    limit = limit or MAX_LOCK_FILES
    d = reservation_dir()
    now = datetime.now()
    entries: List[_Entry] = []
    try:
        names = sorted(n for n in os.listdir(d) if _LOCK_NAME.fullmatch(n))
    except OSError:
        return entries, False
    for name in names[:limit]:
        fp = os.path.join(d, name)
        try:
            st = os.lstat(fp)
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        rec = _clean_record(safety.load_json_dict(fp, _MAX_LOCK_BYTES), st.st_mtime, now)
        if rec is not None:
            rec["_file"] = name
        entries.append(_Entry(name, fp, st.st_mtime, rec))
    return entries, len(names) > limit


def _active(entries: Iterable[_Entry], now: datetime) -> List[dict]:
    return [e.rec for e in entries if e.rec is not None and e.rec["_exp"] > now]


def _public(rec: dict) -> dict:
    return {k: v for k, v in rec.items() if not k.startswith("_")}


@contextlib.contextmanager
def _reserve_lock():
    """Cross-process lock so check + write/delete is one atomic step.

    Raises safety.LockTimeout ("lock busy, try again") after LOCK_TIMEOUT seconds.
    """
    with safety.file_lock(os.path.join(reservation_dir(), ".lock"), LOCK_TIMEOUT):
        yield


def _find_conflict(active: List[dict], path: str, requester: str, mode: str, region: str) -> Optional[dict]:
    """First active lock of another agent that blocks the request, with `_reason`."""
    for lock in active:
        if lock["agent"] == requester or not paths_overlap(path, lock["path"]):
            continue
        if mode == "shared" and lock["mode"] == "shared":
            # Both shared: they only conflict when their regions overlap.
            if region and lock["region"] and _regions_overlap(region, lock["region"]):
                return {**lock, "_reason": "overlapping regions"}
            continue
        return {**lock, "_reason": "exclusive lock held"}
    return None


def _check_conflict(path: str, requester: str, mode: str, region: str) -> Optional[dict]:
    """Check if a reservation request conflicts with existing locks.

    Returns None if no conflict, or the conflicting reservation dict.
    """
    entries, _ = _scan()
    return _find_conflict(_active(entries, datetime.now()), path, requester, mode, region)


def _get_all_reservations_for_path(path: str) -> List[dict]:
    """Active reservations whose path or pattern overlaps `path`."""
    entries, _ = _scan()
    return [r for r in _active(entries, datetime.now()) if paths_overlap(path, r["path"])]


def _lock_file_name(path: str, agent: str, mode: str) -> str:
    h = path_hash(path)
    return f"{h}_{path_hash(agent)}.json" if mode == "shared" else f"{h}.json"


Outcome = Tuple[str, Optional[dict]]  # ("ok" | "conflict" | "limit" | "error", conflicting lock)


def _reserve_batch(items: List[Tuple[str, dict]]) -> List[Outcome]:
    """Reserve several paths under ONE lock and one directory scan.

    Per item: conflict check, per-agent quota, then an atomic file write.
    Raises LockTimeout (nothing written) or TooManyLocks (directory flooded).
    """
    with _reserve_lock():
        entries, truncated = _scan()
        if truncated:
            # Dead files count toward the limit too: remove them (we hold the lock) and look again.
            # Only a directory that is full of LIVE locks stays closed. One full read serves both
            # the cleanup and the message.
            everything, _ = _scan(MAX_CLEANUP_FILES)
            gone: set = set()
            _remove_dead(everything, datetime.now(), gone, _live_agents())
            left = [e for e in everything if e.name not in gone]
            if len(left) > MAX_LOCK_FILES:
                raise TooManyLocks(_flood_message(left))
            entries, _ = _scan()
        now = datetime.now()
        active = _active(entries, now)
        out: List[Outcome] = []
        for path, reservation in items:
            agent, mode = reservation["agent"], reservation.get("mode", "exclusive")
            conflict = _find_conflict(active, path, agent, mode, reservation.get("region", ""))
            if conflict:
                out.append(("conflict", _public(conflict) | {"_reason": conflict["_reason"]}))
                continue
            name = _lock_file_name(path, agent, mode)
            own = {r["_file"] for r in active if r["agent"] == agent}
            if name not in own and len(own) >= MAX_LOCKS_PER_AGENT:
                out.append(("limit", None))
                continue
            try:
                payload = json.dumps(reservation, ensure_ascii=False).encode("utf-8")
                if len(payload) > _MAX_LOCK_BYTES:  # readers would drop it: never grant an invisible lock
                    raise ValueError("lock too large")
                write_atomic(os.path.join(reservation_dir(), name), payload)
            except (OSError, ValueError, safety.SafetyError):
                out.append(("error", None))
                continue
            rec = _clean_record(reservation, time.time(), now)
            if rec is not None:
                rec["_file"] = name
                active = [r for r in active if r["_file"] != name] + [rec]
            out.append(("ok", None))
        return out


def try_atomic_reserve(path: str, reservation: dict) -> tuple:
    """Check conflicts and write the reservation under one lock.

    Returns (success, existing_reservation). Raises TooManyLocks when the agent is at its quota.
    """
    kind, info = _reserve_batch([(path, reservation)])[0]
    if kind == "limit":
        raise TooManyLocks(f"lock limit reached ({MAX_LOCKS_PER_AGENT} per agent); release some first")
    return kind == "ok", info


def _live_agents() -> Optional[set]:
    """Ids of the agents the registry has seen within MAX_TTL (any team: no lock outlives that, so a
    quiet agent keeps its locks), or None when it cannot vouch:
    we are not in it ourselves (not registered, or the registry is unreadable), so an empty answer
    would mean nothing and no lock may be judged by it."""
    try:
        agents = get_registry(_state.WS).all_agents()
    except Exception:
        return None
    if not any(a.agent_id == AGENT for a in agents):
        return None
    return {a.agent_id for a in agents if 0 <= time.time() - a.last_seen < MAX_TTL} | {AGENT}


def _remove_dead(
    entries: Iterable[_Entry], now: datetime, gone: Optional[set] = None, live: Optional[set] = None
) -> List[dict]:
    """Delete expired lock files and long-dead unusable ones. The caller holds the lock.
    Returns the records of the locks it removed (an orphan is marked `_orphan`); `gone` (if given)
    collects the names of every file removed.

    `live` is given only for a flooded directory (`_live_agents`): there a lock is also dead when
    its agent has not been seen by the registry within MAX_TTL and the file is older than ORPHAN_AGE
    (an unusable file has no agent: it is dead at that age too). A repo can ship thousands of
    locks that say they are live for an hour under agent ids that do not exist; nobody can
    release() those, so they would close the directory for up to an hour (P3-4)."""
    removed: List[dict] = []
    for e in entries:
        orphan = False
        if e.rec is not None:
            dead = e.rec["_exp"] < now
            if not dead and live is not None and e.rec["agent"] not in live:
                dead = orphan = abs(time.time() - e.mtime) > ORPHAN_AGE
        else:
            # a future mtime (tar -p, rsync -t) is no excuse; in a flooded directory nobody owns an unusable file
            dead = abs(time.time() - e.mtime) > (ORPHAN_AGE if live is not None else MAX_TTL + _SLACK)
        if not dead:
            continue
        try:
            os.remove(e.path)
        except OSError:
            continue
        if gone is not None:
            gone.add(e.name)
        if e.rec is not None:
            removed.append({**e.rec, "_orphan": True} if orphan else e.rec)
    return removed


def _flood_message(entries: List[_Entry], top: int = 3) -> str:
    """Why the directory is closed, naming who holds the most lock files. Agent ids come from
    files a repo can ship, so only a valid id is shown (anything else is counted as one group)."""
    counts: Dict[str, int] = {}
    for e in entries:
        who = "(unreadable)"
        if e.rec is not None:
            try:
                who = safety.validate_agent(e.rec["agent"])
            except safety.SafetyError:
                who = "(invalid id)"
        counts[who] = counts.get(who, 0) + 1
    worst = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    held = ", ".join(f"{who} ({n} files)" for who, n in worst)
    return (
        f"too many lock files in .reservations ({len(entries)}); most are held by {held}. "
        "The holders can release() them. Expired locks, and locks older than 10 minutes of agents the "
        "registry has not seen for an hour, are removed automatically."
    )


def release_own(paths: Iterable[str]) -> List[str]:
    """Delete THIS agent's locks on `paths` (exclusive and shared). Returns the paths released.

    The one place that removes a caller's locks (release and done use it). Each
    file is read again under the lock and removed only if it is ours, so a lock
    another agent took over after expiry is never touched.
    """
    wanted = {path_key(p): p for p in paths}
    if not wanted:
        return []
    released: List[str] = []
    with _reserve_lock():
        entries, _ = _scan(MAX_CLEANUP_FILES)
        for e in entries:
            if e.rec and e.rec["agent"] == AGENT and path_key(e.rec["path"]) in wanted:
                try:
                    os.remove(e.path)
                except FileNotFoundError:
                    continue
                label = wanted[path_key(e.rec["path"])]
                if label not in released:
                    released.append(label)
    return released


def cleanup_expired_reservations():
    """Remove expired (and long-dead unusable) lock files, then notify. Returns the number of locks removed.

    Best effort: when the lock is busy nothing is removed (expired locks are
    ignored by every reader anyway).
    """
    removed: List[dict] = []
    try:
        with _reserve_lock():
            entries = _scan(MAX_CLEANUP_FILES)[0]
            removed = _remove_dead(entries, datetime.now(), None, _live_agents() if len(entries) > MAX_LOCK_FILES else None)
    except (safety.SafetyError, OSError):  # busy lock, or an unusable lock file: skip, readers ignore expired locks
        return 0
    for rec in removed:
        if not rec.get("_orphan"):  # a flood of forged locks must not become a flood of mail
            _notify(f"TTL expired: {rec['agent']}'s lock on {rec['path']}")
    return len(removed)


def get_active_reservations() -> List[dict]:
    """Get all active (non-expired) reservations."""
    cleanup_expired_reservations()
    entries, _ = _scan()
    return [_public(r) for r in _active(entries, datetime.now())]


def check_reservation_conflict(path: str) -> Optional[dict]:
    """Check if path conflicts with existing reservation (for external callers)."""
    cleanup_expired_reservations()
    return _check_conflict(path, AGENT, "exclusive", "")


def _notify(subject: str, body: str = "", to: str = "all", thread_id: str = "reservations"):
    """Send a notification via SQLite messaging (fire-and-forget)."""
    try:
        from ..messaging import send_message
        db = mail_db_path()
        send_message(
            db_path=db,
            sender=AGENT,
            subject=subject,
            body=body,
            to=to,
            thread_id=thread_id,
            importance="low",
        )
    except Exception:
        pass  # Notifications are best-effort


def _utf8(s: str) -> bool:
    try:
        s.encode("utf-8")
        return True
    except UnicodeEncodeError:
        return False


_NOTE_BAD = set("*?[]{}\"'`\\")  # glob characters and quotes: the note would give wrong advice or read as text
_NOTE_SCAN_LIMIT = 2000  # shortcut: only the first N top-level entries are looked at, enough for a hint


def _top_dirs() -> List[str]:
    """Names of the real top-level directories of the workspace, scanned once per `reserve` call.

    A directory name is repo-controlled text that goes into a reply: only plain printable ones (no control,
    bidi or lone-surrogate characters, at most 100 long) are kept."""
    found: List[str] = []
    try:
        with os.scandir(_state.WS) as it:
            for n, entry in enumerate(it):
                if n >= _NOTE_SCAN_LIMIT:
                    break
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                name = entry.name
                if is_dir and name.isprintable() and len(name) <= 40 and _utf8(name) and not (set(name) & _NOTE_BAD):
                    found.append(name)
    except OSError:
        pass
    return found


def _names_dirs(pattern: str, dirs: List[str]) -> List[str]:
    """The directories (at most 3) whose NAME a one-segment glob matches.

    A glob without `/` matches top-level names only, so `docs*` locks the name `docs` and nothing below
    it (R9 P3-1). The caller is told, because the lock reads as a directory lock and is not one."""
    return sorted(d for d in dirs if glob_match(pattern, d))[:3]


async def tool_reserve(args: dict) -> str:
    """Reserve files/paths for editing with shared/exclusive modes and region hints.

    mode: "exclusive" (default) — only this agent can access
          "shared"    — multiple agents can access if regions don't overlap
    region: optional string describing edit scope (e.g., "auth middleware lines 50-120")
    Limits: ttl 1-3600 s, at most 50 paths per call and 100 active locks per agent.
    """
    try:
        paths = safety.opt_str_list(args, "paths", MAX_PATHS_PER_CALL, MAX_PATH_LEN)
        ttl = safety.opt_int(args, "ttl", 1, MAX_TTL, 600)
        reason = safety.opt_str(args, "reason", S.issue or "editing", 500)
        mode = args.get("mode") or "exclusive"
        region = safety.opt_str(args, "region", "", 500)
    except safety.ArgError as e:
        return j({"error": str(e)})

    if not paths:
        return j(
            {"error": "paths required", "hint": "Provide list of file paths to reserve"}
        )
    if mode not in ("exclusive", "shared"):
        return j({"error": "mode must be 'exclusive' or 'shared'"})

    conflicts = []
    grants = []
    errors = []
    now = datetime.now()
    expires = now + timedelta(seconds=ttl)

    items = []
    for path in paths:
        try:
            normalized = normalize_path(path)
            validate_pattern(normalized)
        except ValueError as e:
            errors.append({"path": path, "error": str(e) if str(e).startswith("Path") else f"invalid path or pattern: {e}"})
            continue
        if covers_workspace(normalized):
            errors.append({
                "path": path,
                "error": "a lock on the whole workspace is not allowed: a pattern must start with a directory name, "
                "not a wildcard (src/**/*.py, not **/*.py); reserve the directories you edit",
            })
            continue
        items.append(
            (
                normalized,
                {
                    "path": normalized,
                    "agent": AGENT,
                    "reason": reason,
                    "mode": mode,
                    "region": region,
                    "created": now.isoformat(),
                    "expires": expires.isoformat(),
                },
            )
        )

    outcomes = _reserve_batch(items) if items else []

    for (normalized, _), (kind, existing) in zip(items, outcomes):
        if kind == "ok":
            grants.append(normalized)
            S.reserved_files.add(normalized)

            # Notify on grant
            region_info = f", region: {region}" if region else ""
            _notify(f"{AGENT} reserved {normalized} ({mode}{region_info})")

            # If shared and others hold it, notify all holders
            if mode == "shared":
                others = _get_all_reservations_for_path(normalized)
                other_agents = sorted({r["agent"] for r in others if r["agent"] != AGENT})
                for agent in other_agents:
                    _notify(
                        f"Shared access: {AGENT} joined {normalized}",
                        body=f"Region: {region or 'unspecified'}. Other holders: {', '.join(other_agents)}. Coordinate to avoid conflicts.",
                        to=agent,
                    )
        elif kind == "conflict":
            holder = existing.get("agent", "unknown")
            holder_mode = existing.get("mode", "exclusive")
            holder_region = existing.get("region", "")
            remaining = ""
            exp = safety.parse_ts(existing.get("expires"))
            if exp is not None:
                remaining = f"{int((exp - now).total_seconds())}s"

            conflicts.append(
                {
                    "path": normalized,
                    "holder": holder,
                    "mode": holder_mode,
                    "region": holder_region,
                    "reason": existing.get("reason", ""),
                    "expires": existing.get("expires", ""),
                }
            )

            # Notify requester about conflict
            _notify(
                f"Cannot reserve {normalized}: held by {holder} ({holder_mode})",
                body=f"Region: {holder_region or 'N/A'}, TTL: {remaining}. Suggestion: wait or claim() a different task.",
                to=AGENT,
            )
        elif kind == "limit":
            errors.append(
                {
                    "path": normalized,
                    "error": f"lock limit reached ({MAX_LOCKS_PER_AGENT} active locks per agent); release some first",
                }
            )
        else:
            errors.append({"path": normalized, "error": "failed to reserve"})

    result = {
        "granted": grants,
        "conflicts": conflicts,
        "expires": expires.isoformat() if grants else None,
    }
    if errors:
        result["errors"] = errors
    notes = []
    dirs = None
    for g in grants:
        if "/" not in g and _has_glob(g):
            dirs = _top_dirs() if dirs is None else dirs
            names = _names_dirs(g, dirs)
            if names:
                notes.append({
                    "path": g,
                    "note": f"{g} matches the directory name {', '.join(names)} only, not the files below it. "
                    f"To lock what is inside, reserve {names[0]}/**",
                })
    if notes:
        result["notes"] = notes

    return j(result)


async def tool_release(args: dict) -> str:
    """Release file reservations."""
    try:
        paths = safety.opt_str_list(args, "paths", MAX_PATHS_PER_CALL, MAX_PATH_LEN)
    except safety.ArgError as e:
        return j({"error": str(e)})

    if not paths:
        paths = sorted(S.reserved_files)

    targets = []
    for path in paths:
        try:
            targets.append(normalize_path(path))
        except ValueError:
            targets.append(path)  # a lock stored under this exact text (an old version's) can still be freed

    released = release_own(targets)
    for path, normalized in zip(paths, targets):
        S.reserved_files.discard(path)
        S.reserved_files.discard(normalized)

    # Notify releases
    for p in released:
        _notify(f"{AGENT} released {p}")

    return j({"released": released})


async def tool_reservations(_args: dict) -> str:
    """List active file reservations."""
    active = get_active_reservations()

    items = [
        {
            "path": r.get("path", ""),
            "agent": r.get("agent", ""),
            "reason": r.get("reason", ""),
            "mode": r.get("mode", "exclusive"),
            "region": r.get("region", ""),
            "expires": r.get("expires", ""),
        }
        for r in active
    ]

    return j(items)
