import hashlib
import json
import os
import sys
import unicodedata
from typing import Any

from . import safety

# Case-insensitive file systems (macOS APFS default, Windows) name one file
# with several spellings; lock identity folds case there so `Src/A.py` and
# `src/a.py` are one lock. On Linux the names are different files, so they stay different.
_FOLD_CASE = sys.platform in ("darwin", "win32")

# Longest normalized path or pattern. Lock files and the glob matcher rely on this bound.
MAX_PATH_LEN = 1024

_GLOB_CHARS = "*?["


def j(data: Any) -> str:
    """Compact JSON serialization."""
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def path_hash(path: str) -> str:
    """Name part of a lock file: 128 bits of SHA-256 (the old 48-bit SHA-1 prefix could be
    collided on purpose to block a chosen path)."""
    return hashlib.sha256(path.encode("utf-8", "surrogatepass")).hexdigest()[:32]


def to_posix_path(path: str) -> str:
    """Convert path to POSIX format (forward slashes) for cross-platform consistency."""
    return path.replace("\\", "/")


def path_key(path: str) -> str:
    """Identity of a path for comparisons: NFC, and case-folded where the file system is."""
    p = unicodedata.normalize("NFC", path)
    return p.casefold() if _FOLD_CASE else p


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # other drive, or a mix of absolute and relative
        return False


def normalize_path(path: str) -> str:
    """Normalize a path or glob to its lock identity inside the workspace.

    Returns a relative POSIX path (`.` for the workspace itself). Symlinks in
    the literal part are resolved (`realpath`), so `link/x.py` and `real/x.py`
    are one lock and a link that leaves the workspace is refused; the part
    from the first glob character on is kept as written. `..` is resolved
    lexically first. Names are NFC.

    Raises:
        ValueError: not a usable path, too long, or outside the workspace.
    """
    from . import state

    if not isinstance(path, str) or not path or "\x00" in path:
        raise ValueError("Invalid path")
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Invalid path") from None
    if len(path) > MAX_PATH_LEN:
        raise ValueError("Path too long")

    ws_real = os.path.realpath(state.WS)
    clean = unicodedata.normalize("NFC", to_posix_path(path))
    if os.path.isabs(clean):
        norm = os.path.normpath(clean)
        # an absolute path must name the workspace itself, as realpath or as configured
        rel = next(
            (os.path.relpath(norm, r) for r in (ws_real, os.path.abspath(state.WS)) if _inside(norm, r)),
            None,
        )
    else:
        rel = os.path.normpath(clean)
    if rel is None or rel == os.pardir or rel.startswith(os.pardir + os.sep):
        raise ValueError(f"Path outside workspace: {path}")

    # literal directory part (resolved on disk) + glob tail (kept as text)
    parts = [] if rel == os.curdir else rel.split(os.sep)
    cut = next((i for i, p in enumerate(parts) if any(c in p for c in _GLOB_CHARS)), len(parts))
    real_head = os.path.realpath(os.path.join(ws_real, *parts[:cut]))
    if not _inside(real_head, ws_real):
        raise ValueError(f"Path outside workspace: {path}")

    rel = os.path.relpath(real_head, ws_real)
    pieces = ([] if rel == os.curdir else rel.split(os.sep)) + parts[cut:]
    result = unicodedata.normalize("NFC", "/".join(pieces)) or "."
    if len(result) > MAX_PATH_LEN:
        raise ValueError("Path too long")
    return result


def ensure_dir(base: str, name: str) -> str:
    """Create (0700) and return the directory `base/name`.

    `base` must exist. A symlink or a non-directory at `name` is refused with
    `safety.UnsafePath`; a looser mode on an existing directory is tightened.
    """
    return safety.private_dir(os.path.join(base, name), under=base)
