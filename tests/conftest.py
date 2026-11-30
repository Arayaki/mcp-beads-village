"""Shared fixtures. Every lane uses these instead of inventing its own.

Why `ws` lives OUTSIDE $HOME: `br` looks for `.beads/` in the cwd and then in
every parent directory up to $HOME and beyond. A scratch dir under $HOME finds
the user's real ~/.beads and a "test" ends up reading or migrating it (seen
while auditing: SYNC_CONFLICT from ~/.beads). So the scratch dir is created
under a system temp root that is not inside $HOME, and BEADS_DIR / BEADS_DB are
pinned so even a stray `br` call cannot leave it.

Fixtures
  ws      pathlib.Path of a fresh workspace dir (real path, outside $HOME).
          Sets state.WS / TEAM / BEADS_VILLAGE_BASE and the BEADS_* env vars,
          resets session state and caches, undoes everything afterwards.
  agent   the agent id ("agent-test"), applied to state and to every module
          that copied `AGENT` at import time.
  br_ws   `ws` after a real `br init` (skipped when `br` is not installed).
"""

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from beads_village import state as st

_AGENT_MODULES = (
    "beads_village.state",
    "beads_village.tools.lifecycle",
    "beads_village.tools.context",
    "beads_village.tools.coordination",
    "beads_village.tools.maintenance",
    "beads_village.tools.messaging",
    "beads_village.tools.reservations",
)


def _under(path: str, root: str) -> bool:
    path, root = os.path.realpath(path), os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _beads_above(path: str) -> bool:
    """True when `path` or any parent holds a `.beads` directory (br would find it)."""
    d = os.path.realpath(path)
    while True:
        if os.path.isdir(os.path.join(d, ".beads")):
            return True
        if os.path.dirname(d) == d:
            return False
        d = os.path.dirname(d)


def _scratch_root() -> str:
    """A temp root that is not inside $HOME and has no `.beads` above it (see module docstring)."""
    home = os.path.expanduser("~")
    for cand in (tempfile.gettempdir(), "/tmp", "/var/tmp"):
        if os.path.isdir(cand) and not _under(cand, home) and not _beads_above(cand):
            return cand
    pytest.skip("no temp directory outside $HOME; refusing to run br tests under it")


@pytest.fixture(autouse=True)
def _no_real_beads_db(monkeypatch, tmp_path):
    """Safety net for EVERY test: a `br` call that is not pinned by a fixture
    fails (CONFIG_ERROR) instead of finding ~/.beads, and nothing a test writes
    under the data base (mail, registry, per-workspace stores) lands in the
    real ~/.beads-village. `ws` overrides both with its own."""
    monkeypatch.setenv("BEADS_DIR", os.path.join(_scratch_root(), "beads-village-no-such-dir", ".beads"))
    monkeypatch.delenv("BEADS_DB", raising=False)
    base = str(tmp_path / "village-base-default")
    monkeypatch.setenv("BEADS_VILLAGE_BASE", base)
    monkeypatch.setattr(st, "BEADS_VILLAGE_BASE", base)


@pytest.fixture
def ws(monkeypatch):
    root = os.path.realpath(tempfile.mkdtemp(prefix="bv-ws-", dir=_scratch_root()))
    assert not _under(root, os.path.expanduser("~")), "ws must be outside $HOME"
    village = os.path.join(root, "village-base")
    work = os.path.join(root, "work")
    os.makedirs(work)

    monkeypatch.setenv("BEADS_WS", work)
    monkeypatch.setenv("BEADS_VILLAGE_BASE", village)
    monkeypatch.setenv("BEADS_DIR", os.path.join(work, ".beads"))
    monkeypatch.delenv("BEADS_DB", raising=False)
    monkeypatch.delenv("BEADS_ALLOWED_WS", raising=False)
    monkeypatch.delenv("BEADS_ALLOW_ANY_WS", raising=False)
    monkeypatch.setattr(st, "WS", work)
    monkeypatch.setattr(st, "TEAM", "test-team")
    monkeypatch.setattr(st, "BEADS_VILLAGE_BASE", village)

    # Fresh session state, also in modules that imported the object by name.
    from beads_village.tools import lifecycle as lc

    fresh = st.State()
    monkeypatch.setattr(st, "S", fresh)
    for name in _AGENT_MODULES[1:]:
        mod = __import__(name, fromlist=["S"])
        if hasattr(mod, "S"):
            monkeypatch.setattr(mod, "S", fresh)
    monkeypatch.setattr(lc, "_backend", None)

    from beads_village import context_store as cs
    from beads_village.messaging import close_all_dbs

    cs.close_all()
    close_all_dbs()
    try:
        yield Path(work)
    finally:
        cs.close_all()
        close_all_dbs()
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture
def agent(monkeypatch):
    name = "agent-test"
    monkeypatch.setenv("BEADS_AGENT", name)
    for modname in _AGENT_MODULES:
        mod = __import__(modname, fromlist=["AGENT"])
        if hasattr(mod, "AGENT"):
            monkeypatch.setattr(mod, "AGENT", name)
    return name


@pytest.fixture
def br_ws(ws, agent):
    """`ws` with a real, pinned `br` database. Skipped without `br`."""
    import subprocess

    if shutil.which("br") is None:
        pytest.skip("br is not installed")
    r = subprocess.run(["br", "init", "--json", f"--db={ws / '.beads' / 'beads.db'}"], cwd=str(ws), capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr.decode()[:200]
    # What the village `init` does for a new database: br sends its first import before the first write, and
    # every write of ours is --no-auto-import, so a database that was never imported would answer SYNC_CONFLICT.
    r = subprocess.run(["br", "sync", "--import-only", "--json", f"--db={ws / '.beads' / 'beads.db'}"], cwd=str(ws), capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr.decode()[:200]
    assert os.path.realpath(str(ws / ".beads")) == os.path.realpath(os.environ["BEADS_DIR"])
    return ws
