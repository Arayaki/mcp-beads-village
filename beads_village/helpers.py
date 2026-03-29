import hashlib
import json
import os
from typing import Any


def j(data: Any) -> str:
    """Compact JSON serialization."""
    return json.dumps(data, separators=(",", ":"), ensure_ascii=False)


def path_hash(path: str) -> str:
    """Generate short hash for file path."""
    return hashlib.sha1(path.encode()).hexdigest()[:12]


def to_posix_path(path: str) -> str:
    """Convert path to POSIX format (forward slashes) for cross-platform consistency."""
    return path.replace("\\", "/")


def normalize_path(path: str) -> str:
    """Normalize and validate path is within workspace.

    Prevents path traversal attacks by ensuring path stays within WS.
    Returns relative path in POSIX format (forward slashes) for cross-platform consistency.

    Raises:
        ValueError: If path is outside workspace
    """
    from .state import WS

    clean_path = path.replace("\\", "/")

    if os.path.isabs(clean_path):
        abs_path = os.path.normpath(clean_path)
    else:
        abs_path = os.path.normpath(os.path.join(WS, clean_path))

    ws_abs = os.path.abspath(WS)

    if not (abs_path.startswith(ws_abs + os.sep) or abs_path == ws_abs):
        raise ValueError(f"Path outside workspace: {path}")

    rel_path = os.path.relpath(abs_path, WS)
    return to_posix_path(rel_path)


def ensure_dir(base: str, name: str) -> str:
    """Ensure directory exists and return path."""
    d = os.path.join(base, name)
    os.makedirs(d, exist_ok=True)
    return d
