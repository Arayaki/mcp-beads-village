"""The one rule for where a program may come from (R14, reverify-r13 P2-1; audit B-1, D-02).

A repo (or an npm dependency of it) can plant a file named `br`, `bv`, `python3` or `xterm`. The server then
runs the repo's program as the user. So a program is only ever looked up in the PATH directories this rule
keeps, and the lookup is done here, one directory at a time, by us (never by the OS or `shutil.which`, which on
Windows tries the current directory first even for an explicit path).

A PATH directory is dropped when it is

* empty or relative (`""` and `.` mean the current directory; on Windows `C:x` and `\\x` are not absolute),
* a `node_modules/.bin` (npx / npm exec put `<cwd>/node_modules/.bin` and those of every parent first),
* inside a directory the repo controls: the CWD and the workspace, after resolving symlinks.

A "repo directory" is not one if it is the user's home or contains it (or is a filesystem root): a client
started from `~` or `/` has no repo there, and dropping every PATH entry would only break the server.

`bin/lib/exec.js` (`trustedDirs`) holds the same rule for the Node launcher. `tests/trusted_dirs_table.json` is
the table both sides are tested against: change one side, change the table, and the other side fails.

shortcut: names are compared as text after `realpath`; a case-insensitive file system that spells a directory
in another case than the CWD (macOS, Windows through a symlink) is not folded, upgrade when someone hits it.
Windows: a UNC share is not trusted at all; `\\\\?\\C:\\x` is read as `C:\\x`; trailing dots and spaces of a segment are
dropped; an entry with a `:` after the drive is refused; 8.3 names (`REPO~1`) are only resolved where `realpath` can
(on Windows itself), the table tests the lexical part.
A link named like the program that leads into the repo is skipped (a developer whose `~/.cargo/bin/br` links into
the project being served does not get that br; install it elsewhere).
"""

import ntpath
import os
import posixpath
import re
from typing import Iterable, List, Optional

_WIN_ABS = re.compile(r"^[A-Za-z]:[\\/]")  # a drive path; a UNC share is a network place, not a trusted one
_WIN_VERBATIM = re.compile(r"^[\\/]{2}[?.][\\/]")  # \\?\C:\x and \\.\C:\x are C:\x
_NODE_BIN = re.compile(r"(^|[\\/])node_modules[\\/]\.bin\Z", re.IGNORECASE)


def _is_windows(windows: Optional[bool]) -> bool:
    return os.name == "nt" if windows is None else windows


def _norm(p: str, windows: bool) -> str:
    """Absolute `p` as one comparable spelling: separators folded, `..` resolved, no trailing separator."""
    if windows:
        # Windows drops trailing dots and spaces of a segment (`C:\\repo.\\tools` is `C:\\repo\\tools`)
        segs = [x if x in (".", "..") else x.rstrip(". ") for x in re.split(r"[\\/]", _WIN_VERBATIM.sub("", p))]
        return ntpath.normcase(ntpath.normpath("\\".join(segs)))
    return re.sub(r"^/+", "/", posixpath.normpath(p))


def _real(p: str, windows: bool) -> str:
    """`realpath` when the file system is the one this process runs on, else the same as `_norm`."""
    if windows == (os.name == "nt"):
        try:
            return _norm(os.path.realpath(p), windows)
        except (OSError, ValueError):
            pass
    return _norm(p, windows)


def _inside(child: str, parent: str, windows: bool) -> bool:
    sep = "\\" if windows else "/"
    return child == parent or child.startswith(parent if parent.endswith(sep) else parent + sep)


def _is_absolute(d: str, windows: bool) -> bool:
    return bool(_WIN_ABS.match(_WIN_VERBATIM.sub("", d))) if windows else d.startswith("/")


def _repo_roots(roots: Iterable[str], home: str, windows: bool) -> List[str]:
    """Spellings (as given and resolved) of the directories the repo controls. Not: home, a directory that
    contains home, or a filesystem root."""
    out: List[str] = []
    h = [_norm(home, windows), _real(home, windows)] if home and _is_absolute(home, windows) else []
    for r in roots:
        if not r or not _is_absolute(r, windows):
            continue
        for s in {_norm(r, windows), _real(r, windows)}:
            drive_root = (ntpath if windows else posixpath).dirname(s) == s
            if drive_root or any(_inside(x, s, windows) for x in h):
                continue
            out.append(s)
    return out


def _trusted(d: str, repo: List[str], windows: bool) -> bool:
    if not d or "\0" in d or not _is_absolute(d, windows):
        return False
    if windows and ":" in _WIN_VERBATIM.sub("", d)[2:]:
        return False  # an alternate data stream (`C:\\x::$DATA`) or a device spelling
    lexical = _norm(d, windows)
    real = _real(d, windows)
    if _NODE_BIN.search(lexical) or _NODE_BIN.search(real):
        return False
    return not any(_inside(x, r, windows) for r in repo for x in (lexical, real))


def trusted_dirs(path_value: str, roots: Iterable[str] = (), home: str = "", windows: Optional[bool] = None) -> List[str]:
    """The directories of `path_value` a program may be taken from. `roots` are the CWD and the workspace."""
    windows = _is_windows(windows)
    repo = _repo_roots(roots, home, windows)
    dirs = (r.strip('"') if windows else r for r in path_value.split(";" if windows else ":"))
    return [d for d in dirs if _trusted(d, repo, windows)]


def _home() -> str:
    return os.path.expanduser("~")


def repo_roots_now(extra: Iterable[Optional[str]] = ()) -> List[str]:
    """The CWD, the workspace the server serves (`state.WS`, `BEADS_WS`) and `extra`."""
    from . import state

    try:
        cwd = os.getcwd()
    except OSError:  # the CWD was deleted: the other roots still apply
        cwd = ""
    roots = [cwd, os.environ.get("BEADS_WS", ""), getattr(state, "WS", ""), *extra]
    return [r for r in roots if r]


def trusted_path(environ=None, workspace: Optional[str] = None) -> str:
    """`environ["PATH"]` reduced to `trusted_dirs`, joined with this platform's separator."""
    environ = os.environ if environ is None else environ
    return os.pathsep.join(trusted_dirs(environ.get("PATH", ""), repo_roots_now([workspace]), _home()))


def trusted_dir(directory: str, workspace: Optional[str] = None) -> bool:
    """True if a program in `directory` passes the rule: for a program named by an environment variable or
    a fixed place (`BEADS_BV`, `~/go/bin`) instead of a PATH search."""
    windows = _is_windows(None)
    return _trusted(directory, _repo_roots(repo_roots_now([workspace]), _home(), windows), windows)


def _candidates(name: str, windows: bool, environ) -> List[str]:
    if not windows:
        return [name]
    exts = [e for e in (environ.get("PATHEXT") or ".COM;.EXE;.BAT;.CMD").split(";") if e]
    return [name + e for e in exts] + [name]


def find_all(name: str, environ=None, workspace: Optional[str] = None, dirs: Optional[List[str]] = None) -> List[str]:
    """Absolute paths of the executable files called `name`, one per trusted directory, in PATH order.
    `dirs` replaces the PATH search (tests)."""
    environ = os.environ if environ is None else environ
    if not name or os.sep in name or (os.altsep and os.altsep in name):
        return []
    windows = os.name == "nt"
    if dirs is None:
        dirs = trusted_dirs(environ.get("PATH", ""), repo_roots_now([workspace]), _home())
    repo = _repo_roots(repo_roots_now([workspace]), _home(), windows)
    found: List[str] = []
    for d in dirs:
        for c in _candidates(name, windows, environ):
            p = os.path.join(d, c)
            if not (os.path.isfile(p) and (windows or os.access(p, os.X_OK))):
                continue
            # a link in a trusted directory that leads into the repo is the repo's program (R14 break P3-4)
            if os.path.islink(p) and not _trusted(os.path.dirname(os.path.realpath(p)), repo, windows):
                continue
            found.append(p)
            break
    return found


def find(name: str, environ=None, workspace: Optional[str] = None, dirs: Optional[List[str]] = None) -> Optional[str]:
    """The first of `find_all`, or None."""
    return next(iter(find_all(name, environ, workspace, dirs)), None)
