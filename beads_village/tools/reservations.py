"""File reservations with shared/exclusive locks, region hints, and auto-notifications."""

import contextlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from typing import Optional, List

from ..state import AGENT, S, reservation_dir, mail_db_path, mail_dir
from ..helpers import j, path_hash, normalize_path


def _write_reservation(res_file: str, reservation: dict) -> tuple:
    """Write reservation via temp file + atomic replace.

    Returns:
        (success: bool, existing_reservation: Optional[dict])
    """
    fd = None
    tmp_path = None
    try:
        fd, tmp_path = tempfile.mkstemp(dir=reservation_dir(), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = None
            json.dump(reservation, f)

        os.replace(tmp_path, res_file)
        tmp_path = None
        return True, None
    except OSError:
        return False, None
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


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


_GLOB_CHARS = set("*?[")


def _has_glob(p: str) -> bool:
    return any(c in _GLOB_CHARS for c in p)


def _glob_regex(pattern: str) -> "re.Pattern":
    """Glob -> regex. `**` spans dirs, `*` and `?` stay inside one segment."""
    out = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out.append(re.escape(c))
                i += 1
            else:
                out.append(pattern[i : end + 1])
                i = end + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z")


def _literal_prefix(p: str) -> str:
    """Path part before the first glob char."""
    for i, c in enumerate(p):
        if c in _GLOB_CHARS:
            return p[:i]
    return p


def paths_overlap(a: str, b: str) -> bool:
    """True if two reserved paths or glob patterns can touch the same file.

    - Same path, or one is a directory that contains the other.
    - A plain path that matches the other's glob.
    - Two globs whose fixed prefixes nest (conservative: may over-report).
    """
    a, b = a.rstrip("/"), b.rstrip("/")
    if a == b or a == "." or b == ".":
        return True
    ga, gb = _has_glob(a), _has_glob(b)
    if not ga and not gb:
        return a.startswith(b + "/") or b.startswith(a + "/")
    if ga and not gb:
        return bool(_glob_regex(a).match(b)) or _literal_prefix(a).startswith(b + "/")
    if gb and not ga:
        return bool(_glob_regex(b).match(a)) or _literal_prefix(b).startswith(a + "/")
    pa, pb = _literal_prefix(a), _literal_prefix(b)
    return pa.startswith(pb) or pb.startswith(pa)


def _get_all_reservations_for_path(path: str) -> List[dict]:
    """Active reservations whose path or pattern overlaps `path`."""
    d = reservation_dir()
    now = datetime.now()
    result = []

    try:
        for fname in os.listdir(d):
            if not fname.endswith(".json"):
                continue
            fp = os.path.join(d, fname)
            try:
                with open(fp, encoding="utf-8") as f:
                    res = json.load(f)
                if datetime.fromisoformat(res["expires"]) > now and paths_overlap(
                    path, res.get("path", "")
                ):
                    res["_file"] = fname
                    result.append(res)
            except (json.JSONDecodeError, OSError, KeyError, ValueError):
                pass
    except OSError:
        pass

    return result


@contextlib.contextmanager
def _reserve_lock():
    """Cross-process lock so conflict check + write is one atomic step."""
    lock_path = os.path.join(reservation_dir(), ".lock")
    f = open(lock_path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        try:
            if sys.platform == "win32":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        finally:
            f.close()


def _check_conflict(path: str, requester: str, mode: str, region: str) -> Optional[dict]:
    """Check if a reservation request conflicts with existing locks.

    Returns None if no conflict, or the conflicting reservation dict.
    """
    existing = _get_all_reservations_for_path(path)
    if not existing:
        return None

    for lock in existing:
        if lock.get("agent") == requester:
            continue  # Same agent, allow

        lock_mode = lock.get("mode", "exclusive")

        if mode == "shared" and lock_mode == "shared":
            # Both shared — check region overlap
            lock_region = lock.get("region", "")
            if region and lock_region and _regions_overlap(region, lock_region):
                return {**lock, "_reason": "overlapping regions"}
            # Different or no regions → allow shared access
            continue

        # Any exclusive involved → conflict
        return {**lock, "_reason": "exclusive lock held"}

    return None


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


def _try_reserve_unlocked(path: str, reservation: dict) -> tuple:
    """Atomically try to create or take over a reservation file.

    For shared mode, allows multiple reservation files per path.
    For exclusive mode, uses O_CREAT|O_EXCL for new file creation.

    Returns:
        (success: bool, existing_reservation: Optional[dict])
    """
    mode = reservation.get("mode", "exclusive")
    region = reservation.get("region", "")
    h = path_hash(path)
    now = datetime.now()

    # Check for conflicts first
    conflict = _check_conflict(path, reservation["agent"], mode, region)
    if conflict:
        return False, conflict

    if mode == "shared":
        # For shared locks, create a unique file per agent
        res_file = os.path.join(reservation_dir(), f"{h}_{path_hash(reservation['agent'])}.json")
    else:
        res_file = os.path.join(reservation_dir(), f"{h}.json")

    # Try atomic create for new files
    try:
        fd = os.open(res_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        pass
    except OSError:
        return False, None
    else:
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(reservation, f)
            return True, None
        except OSError:
            try:
                os.unlink(res_file)
            except OSError:
                pass
            return False, None

    # File exists — check if expired or same agent
    try:
        with open(res_file, encoding="utf-8") as f:
            existing = json.load(f)
        if datetime.fromisoformat(existing["expires"]) > now:
            if existing["agent"] != reservation["agent"]:
                return False, existing
    except (json.JSONDecodeError, OSError, KeyError, ValueError):
        pass

    return _write_reservation(res_file, reservation)


def try_atomic_reserve(path: str, reservation: dict) -> tuple:
    """Check conflicts and write the reservation under one lock."""
    with _reserve_lock():
        return _try_reserve_unlocked(path, reservation)


def cleanup_expired_reservations():
    """Remove expired reservations and notify."""
    now = datetime.now()
    d = reservation_dir()
    cleaned = 0

    try:
        for fname in os.listdir(d):
            if not fname.endswith(".json"):
                continue
            fp = os.path.join(d, fname)
            try:
                with open(fp, encoding="utf-8") as file:
                    res = json.load(file)
                if datetime.fromisoformat(res["expires"]) < now:
                    agent = res.get("agent", "unknown")
                    path = res.get("path", "unknown")
                    os.remove(fp)
                    cleaned += 1
                    _notify(f"TTL expired: {agent}'s lock on {path}")
            except (json.JSONDecodeError, OSError, KeyError, ValueError):
                pass
    except OSError:
        pass

    return cleaned


def get_active_reservations() -> List[dict]:
    """Get all active (non-expired) reservations."""
    cleanup_expired_reservations()
    now = datetime.now()
    d = reservation_dir()
    active = []

    try:
        for fname in os.listdir(d):
            if not fname.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, fname), encoding="utf-8") as fp:
                    res = json.load(fp)
                if datetime.fromisoformat(res["expires"]) > now:
                    active.append(res)
            except (json.JSONDecodeError, OSError, KeyError, ValueError):
                pass
    except OSError:
        pass

    return active


def check_reservation_conflict(path: str) -> Optional[dict]:
    """Check if path conflicts with existing reservation (for external callers)."""
    cleanup_expired_reservations()
    return _check_conflict(path, AGENT, "exclusive", "")


async def tool_reserve(args: dict) -> str:
    """Reserve files/paths for editing with shared/exclusive modes and region hints.

    mode: "exclusive" (default) — only this agent can access
          "shared"    — multiple agents can access if regions don't overlap
    region: optional string describing edit scope (e.g., "auth middleware lines 50-120")
    """
    paths = args.get("paths", [])
    if isinstance(paths, str):
        paths = [paths]

    if not paths:
        return j(
            {"error": "paths required", "hint": "Provide list of file paths to reserve"}
        )

    ttl = args.get("ttl", 600)
    reason = args.get("reason", S.issue or "editing")
    mode = args.get("mode", "exclusive")
    region = args.get("region", "")

    if mode not in ("exclusive", "shared"):
        return j({"error": "mode must be 'exclusive' or 'shared'"})

    conflicts = []
    grants = []
    errors = []
    now = datetime.now()
    expires = now + timedelta(seconds=ttl)

    for path in paths:
        try:
            normalized = normalize_path(path)
        except ValueError as e:
            errors.append({"path": path, "error": str(e)})
            continue

        reservation = {
            "path": normalized,
            "agent": AGENT,
            "reason": reason,
            "mode": mode,
            "region": region,
            "created": now.isoformat(),
            "expires": expires.isoformat(),
        }

        success, existing = try_atomic_reserve(normalized, reservation)

        if success:
            grants.append(normalized)
            S.reserved_files.add(normalized)

            # Notify on grant
            region_info = f", region: {region}" if region else ""
            _notify(f"{AGENT} reserved {normalized} ({mode}{region_info})")

            # If shared and others hold it, notify all holders
            if mode == "shared":
                others = _get_all_reservations_for_path(normalized)
                other_agents = [r["agent"] for r in others if r["agent"] != AGENT]
                if other_agents:
                    for agent in other_agents:
                        _notify(
                            f"Shared access: {AGENT} joined {normalized}",
                            body=f"Region: {region or 'unspecified'}. Other holders: {', '.join(other_agents)}. Coordinate to avoid conflicts.",
                            to=agent,
                        )
        elif existing:
            holder = existing.get("agent", "unknown")
            holder_mode = existing.get("mode", "exclusive")
            holder_region = existing.get("region", "")
            remaining = ""
            try:
                exp = datetime.fromisoformat(existing["expires"])
                remaining = f"{int((exp - now).total_seconds())}s"
            except (KeyError, ValueError):
                pass

            conflict_info = {
                "path": normalized,
                "holder": holder,
                "mode": holder_mode,
                "region": holder_region,
                "reason": existing.get("reason", ""),
                "expires": existing.get("expires", ""),
            }
            conflicts.append(conflict_info)

            # Notify requester about conflict
            _notify(
                f"Cannot reserve {normalized}: held by {holder} ({holder_mode})",
                body=f"Region: {holder_region or 'N/A'}, TTL: {remaining}. Suggestion: wait or claim() a different task.",
                to=AGENT,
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

    return j(result)


async def tool_release(args: dict) -> str:
    """Release file reservations."""
    paths = args.get("paths", [])

    if not paths:
        paths = list(S.reserved_files)

    if isinstance(paths, str):
        paths = [paths]

    released = []

    for path in paths:
        try:
            normalized = normalize_path(path)
        except ValueError:
            normalized = path

        # Check both exclusive and shared lock files
        h = path_hash(normalized)
        d = reservation_dir()
        for suffix in [f"{h}.json", f"{h}_{path_hash(AGENT)}.json"]:
            res_file = os.path.join(d, suffix)
            if os.path.exists(res_file):
                try:
                    with open(res_file, encoding="utf-8") as f:
                        res = json.load(f)
                    if res.get("agent") == AGENT:
                        os.remove(res_file)
                        if normalized not in released:
                            released.append(normalized)
                except (json.JSONDecodeError, OSError):
                    pass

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
