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


def _cwd() -> str:
    try:
        return os.getcwd()
    except OSError:
        return ""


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


def trusted_file(path: str, workspace: Optional[str] = None) -> bool:
    """True if the program file `path` passes the rule: in a trusted directory, and, when it is a link, the link
    leads to a trusted directory too. For a program named by an environment variable or a fixed place (`BEADS_BV`,
    `~/go/bin`), the same test `find_all` makes for a PATH hit (R15 P3-5)."""
    windows = _is_windows(None)
    repo = _repo_roots(repo_roots_now([workspace]), _home(), windows)
    return _trusted(os.path.dirname(path), repo, windows) and _link_ok(path, repo, windows)


def _link_ok(p: str, repo: List[str], windows: bool) -> bool:
    """A link in a trusted directory that leads into the repo is the repo's program (R14 break P3-4)."""
    return not os.path.islink(p) or _trusted(os.path.dirname(os.path.realpath(p)), repo, windows)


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
            if not _link_ok(p, repo, windows):
                continue
            found.append(p)
            break
    return found


# control, line separator, bidi, zero-width and other invisible format characters (Unicode Cf and the fillers that draw nothing).
# U+200C/U+200D (joiners) stay: Persian, Devanagari and emoji text needs them.
INVISIBLE = r"\u00ad\u034f\u0600-\u0605\u061c\u06dd\u070f\u0890\u0891\u08e2\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\u2800\u3164\ufe00-\ufe0f\ufeff\ufff9-\ufffb\uffa0\U000e0000-\U000e007f\U000e0100-\U000e01ef\U000110bd\U000110cd\U00013430-\U0001343f\U0001bca0-\U0001bca3\U0001d173-\U0001d17a"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f" + INVISIBLE + "]")
_LOOKS_LIKE_BR = re.compile(r"`\s*br\s|(?:^|\s)--(?:force|merge|import-only|flush-only|allow-stale|no-auto-import)(?=$|[\s=])")


def _plain(text: str) -> str:
    """A directory name (the user's PATH, the repo's folders) shown in a message: no control, bidi or zero-width
    character, no backtick to close the code span it sits in, bounded, and no br command a reader could run
    (R17 P3-2). The same rule is in `bin/lib/exec.js` (`plain`)."""
    text = _CONTROL.sub("?", text)
    if _LOOKS_LIKE_BR.search(text):
        return f"<a name of {len(text)} characters that reads like a br command>"
    text = text.replace("`", "'")
    return text if len(text) <= 200 else "..." + text[-197:]  # the tail tells directories apart


def why_missing(name: str, environ=None, workspace: Optional[str] = None) -> str:
    """"" when no PATH entry the rule dropped holds an executable `name`. Else one sentence: where it is and why it
    is not used. A client started with a CWD that holds the tools (`/usr`, `/opt/homebrew`) loses all of them, and
    "not found" alone sends the user to install what is already there (R15 P3-4). The rule is not weakened."""
    from . import state

    environ = os.environ if environ is None else environ
    if not name or os.sep in name or (os.altsep and os.altsep in name):
        return ""
    windows = os.name == "nt"
    kept = set(trusted_dirs(environ.get("PATH", ""), repo_roots_now([workspace]), _home(), windows))
    where = [("the current directory", _cwd()), ("the workspace", os.environ.get("BEADS_WS", "")),
             ("the workspace", getattr(state, "WS", "")), ("the workspace", workspace or "")]
    for d in environ.get("PATH", "").split(";" if windows else ":"):
        d = d.strip('"') if windows else d
        if d in kept or not _is_absolute(d, windows):
            continue
        if not any(os.path.isfile(os.path.join(d, c)) and (windows or os.access(os.path.join(d, c), os.X_OK)) for c in _candidates(name, windows, environ)):
            continue
        spelled = (_norm(d, windows), _real(d, windows))
        for label, root in where:
            repo = _repo_roots([root], _home(), windows) if root else []
            if any(_inside(x, r, windows) for r in repo for x in spelled):
                verb = "is inside" if any(_inside(spelled[0], r, windows) for r in repo) else "leads into"  # a link: only its target is inside
                return (f"`{name}` is in `{_plain(d)}` on PATH, which {verb} {label} `{_plain(root)}`, and a program inside the "
                        "directory being served is never run. Start the client from the project folder, not from a directory that holds your tools.")
        if any(_NODE_BIN.search(x) for x in spelled):
            return f"`{name}` is in `{_plain(d)}` on PATH, a node_modules/.bin directory, and the programs a repo ships are never run."
    return ""


def find(name: str, environ=None, workspace: Optional[str] = None, dirs: Optional[List[str]] = None) -> Optional[str]:
    """The first of `find_all`, or None."""
    return next(iter(find_all(name, environ, workspace, dirs)), None)
