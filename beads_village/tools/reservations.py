import json
import os
import tempfile
from datetime import datetime, timedelta
from typing import Optional, List

from ..state import AGENT, S, reservation_dir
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


def try_atomic_reserve(path: str, reservation: dict) -> tuple:
    """Atomically try to create or take over a reservation file.

    Uses O_CREAT|O_EXCL for new file creation to eliminate TOCTOU race.
    Falls back to read-then-replace for existing files (expired/same-agent).

    Returns:
        (success: bool, existing_reservation: Optional[dict])
    """
    res_file = os.path.join(reservation_dir(), f"{path_hash(path)}.json")
    now = datetime.now()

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

    try:
        with open(res_file, encoding="utf-8") as f:
            existing = json.load(f)
        if datetime.fromisoformat(existing["expires"]) > now:
            if existing["agent"] != AGENT:
                return False, existing
    except (json.JSONDecodeError, OSError, KeyError, ValueError):
        pass

    return _write_reservation(res_file, reservation)


def cleanup_expired_reservations():
    """Remove expired reservations."""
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
                    os.remove(fp)
                    cleaned += 1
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
    """Check if path conflicts with existing reservation."""
    cleanup_expired_reservations()
    now = datetime.now()
    res_file = os.path.join(reservation_dir(), f"{path_hash(path)}.json")

    if os.path.exists(res_file):
        try:
            with open(res_file, encoding="utf-8") as f:
                existing = json.load(f)
            if datetime.fromisoformat(existing["expires"]) > now:
                if existing["agent"] != AGENT:
                    return existing
        except (json.JSONDecodeError, OSError, KeyError, ValueError):
            pass

    return None


async def tool_reserve(args: dict) -> str:
    """Reserve files/paths for exclusive editing.

    Use this before editing files to prevent conflicts with other agents.
    Reservations expire after TTL seconds.
    Uses atomic file creation to prevent race conditions.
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
            "created": now.isoformat(),
            "expires": expires.isoformat(),
        }

        success, existing = try_atomic_reserve(normalized, reservation)

        if success:
            grants.append(normalized)
            S.reserved_files.add(normalized)
        elif existing:
            conflicts.append(
                {
                    "path": normalized,
                    "holder": existing["agent"],
                    "reason": existing.get("reason", ""),
                    "expires": existing["expires"],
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

        res_file = os.path.join(reservation_dir(), f"{path_hash(normalized)}.json")
        if os.path.exists(res_file):
            try:
                with open(res_file, encoding="utf-8") as f:
                    res = json.load(f)
                if res.get("agent") == AGENT:
                    os.remove(res_file)
                    released.append(normalized)
            except (json.JSONDecodeError, OSError):
                pass
        S.reserved_files.discard(path)
        S.reserved_files.discard(normalized)

    return j({"released": released})


async def tool_reservations(_args: dict) -> str:
    """List active file reservations."""
    active = get_active_reservations()

    items = [
        {
            "path": r.get("path", ""),
            "agent": r.get("agent", ""),
            "reason": r.get("reason", ""),
            "expires": r.get("expires", ""),
        }
        for r in active
    ]

    return j(items)
