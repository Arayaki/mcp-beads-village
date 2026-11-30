"""Lane L2: commands passed to `br` and `bv` (audit B-1..B-10, C-15, C-02 update).

Most tests drive the public tool functions, and the real `br` where the
behaviour is what matters (`br_ws` pins BEADS_DIR to a scratch dir outside
$HOME). Nothing here touches ~/.beads.
"""

import json
import os
import shlex
import sqlite3
import subprocess
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from beads_village import safety
from beads_village.bv_manager import BvManager
from beads_village.cli_backend import BeadsBackend
from beads_village.tools import TOOLS
from beads_village.tools import br_tools, bv_tools, issues as iss, maintenance as mt

from .conftest import _scratch_root


async def call(name, args=None):
    """Run a tool function directly (the path the audit used). Returns the
    parsed JSON; raises SafetyError like the dispatcher would see it."""
    return json.loads(await TOOLS[name]["fn"](args or {}))


def is_rejected(exc_or_result) -> bool:
    return isinstance(exc_or_result, safety.SafetyError) or (
        isinstance(exc_or_result, dict) and bool(exc_or_result.get("error"))
    )


async def rejected(name, args) -> bool:
    """True when a tool refuses `args` cleanly (SafetyError or an error JSON).
    Any other exception (AttributeError, TypeError...) is a bug and propagates."""
    try:
        return is_rejected(await call(name, args))
    except safety.SafetyError:
        return True


def run_br(cwd, *args, beads_dir=None):
    env = dict(os.environ)
    if beads_dir:
        env["BEADS_DIR"] = str(beads_dir)
    r = subprocess.run(["br", *args], cwd=str(cwd), capture_output=True, env=env, timeout=30)
    out = r.stdout.decode().strip()
    try:
        return json.loads(out)
    except ValueError:
        return out


def new_issue(cwd, title, **kw):
    return run_br(cwd, "create", "--json", f"--description={kw.get('desc', 'd')}", "--", title)["id"]


def events(ws_dir):
    con = sqlite3.connect(str(Path(ws_dir) / ".beads" / "beads.db"))
    try:
        return con.execute("select issue_id, event_type, actor from events").fetchall()
    finally:
        con.close()


@pytest.fixture
def other_db():
    """A second, unrelated br project with one SECRET issue (outside $HOME)."""
    d = Path(tempfile.mkdtemp(prefix="bv-other-", dir=_scratch_root()))
    run_br(d, "init", "--json", beads_dir=d / ".beads")
    iid = run_br(d, "create", "--json", "-p", "2", "--", "SECRET other db issue", beads_dir=d / ".beads")["id"]
    yield d, iid
    import shutil

    shutil.rmtree(d, ignore_errors=True)


def other_status(d, iid):
    return run_br(d, "show", "--json", "--", iid, beads_dir=d / ".beads")[0]["status"]


HOSTILE = [
    "--db=/tmp/x/.beads/beads.db", "--db", "-h", "--help", "-", "--", "--no-db", "--actor=evil",
    "--allow-stale", "--lock-timeout=1", " --db=x", "\n--db=x", "-x", "--design",
]


# ------------------------------------------------------------------ B-2: the sink

@pytest.mark.parametrize("bad", HOSTILE)
@pytest.mark.parametrize(
    "cmd",
    [
        ("show",), ("update",), ("close",), ("defer",), ("undefer",), ("graph",),
        ("delete",), ("dep", "add", "x-1"), ("coordination", "reclaim"),
    ],
)
def test_b2_sink_refuses_flag_shaped_positionals(cmd, bad):
    """Whatever the call site did, a token that looks like a flag never reaches
    br as a positional (position 1) nor as a stray token."""
    b = BeadsBackend("/tmp", actor="agent-1")
    for args in ((*cmd, bad), (*cmd, "x-1", bad), (*cmd, "x-1", "--claim", bad)):
        with pytest.raises(safety.ArgError):
            b.build_cmd(*args)


@pytest.mark.parametrize("bad", [None, 5, ["x-1"], {"a": 1}, b"x-1", "", "a b", "../x", "x" * 65, "a\x00b", "a\ud800"])
def test_b2_sink_validates_id_shape(bad):
    b = BeadsBackend("/tmp", actor="agent-1")
    with pytest.raises(safety.ArgError):
        b.build_cmd("show", bad)
    with pytest.raises(safety.ArgError):
        b.build_cmd("defer", "x-1", bad)


def test_b2_sink_limits_ids_and_unknown_commands():
    b = BeadsBackend("/tmp", actor="a-1")
    assert b.build_cmd("show", *[f"x-{i}" for i in range(50)])
    with pytest.raises(safety.ArgError):
        b.build_cmd("show", *[f"x-{i}" for i in range(51)])
    for cmd in (("nope",), ("doctor", "undo"), ("doctor", "--repair", "undo"), ("config", "set", "a"), ()):
        with pytest.raises(safety.ArgError):
            b.build_cmd(*cmd)


@pytest.mark.parametrize(
    "args,positionals",
    [
        (("show", "x-1", "x-2"), ["x-1", "x-2"]),
        (("update", "x-1", "--claim"), ["x-1"]),
        (("update", "x-1", "--append-notes", "--db=zzz", "--if-unchanged", "t"), ["x-1"]),
        (("create", "T", "-t", "bug", "-p", "1", "--description", "--db=x", "--labels", "a,b", "--deps", "blocks:x-1"), ["T"]),
        (("close", "x-1", "--reason", "-- a reason"), ["x-1"]),
        (("dep", "add", "x-1", "x-2", "--type", "discovered-from"), ["x-1", "x-2"]),
        (("defer", "x-1", "x-2", "--until", "+1h"), ["x-1", "x-2"]),
        (("graph", "x-1", "--compact", "--all"), ["x-1"]),
        (("search", "needle", "--status", "open", "--limit", "5"), ["needle"]),
        (("coordination", "reclaim", "x-1", "--expected-assignee", "", "--if-unchanged", "t", "--reservations", "/a", "--agents", "/b"), ["x-1"]),
    ],
)
def test_b2_flags_come_first_then_double_dash_then_positionals(args, positionals):
    """br: tokens after `--` are positionals, so every flag must precede it, and
    every flag value is joined to its flag (never a loose token)."""
    cmd = BeadsBackend("/tmp", actor="agent-1").build_cmd(*args)
    assert cmd.count("--") == 1
    i = cmd.index("--")
    words = 2 if args[0] in ("dep", "coordination") else 1
    assert cmd[1 : 1 + words] == list(args[:words])
    assert cmd[i + 1 :] == positionals
    assert all(t.startswith("-") for t in cmd[1 + words : i]), cmd
    if "--db=zzz" in args:  # a flag-looking VALUE stays inside its own token
        assert "--append-notes=--db=zzz" in cmd and "--db=zzz" not in cmd
    if "-- a reason" in args:
        assert "--reason=-- a reason" in cmd


@pytest.mark.asyncio
async def test_b2_show_cannot_read_another_db(br_ws, other_db):
    d, iid = other_db
    flag = f"--db={d}/.beads/beads.db"
    for name, a in (("show", {"id": flag}), ("graph", {"issue": flag, "all": True})):
        try:
            out = await TOOLS[name]["fn"](a)
        except safety.SafetyError:
            continue
        assert "SECRET" not in out


@pytest.mark.asyncio
async def test_b2_defer_cannot_write_another_db(br_ws, other_db):
    d, iid = other_db
    flag = f"--db={d}/.beads/beads.db"
    for name in ("defer", "undefer"):
        assert await rejected(name, {"ids": [flag, iid]})
    assert other_status(d, iid) == "open"


@pytest.mark.asyncio
async def test_b2_sink_blocks_it_even_if_a_tool_forgets_to_validate(br_ws, other_db):
    """The guard is in `run`, not in the tools: call the backend directly."""
    d, iid = other_db
    b = BeadsBackend(str(br_ws), actor="agent-test")
    flag = f"--db={d}/.beads/beads.db"
    for args in (("show", flag), ("defer", flag, iid), ("defer", iid, flag), ("graph", flag, "--all"), ("undefer", flag, iid)):
        r = b.run(*args)
        assert isinstance(r, dict) and r.get("error"), args
        assert "SECRET" not in json.dumps(r)
    assert other_status(d, iid) == "open"


@pytest.mark.asyncio
async def test_b2_free_text_values_stay_literal(br_ws):
    """Values that look like flags are data: stored verbatim, no side effect."""
    r = await call("add", {"title": "t1", "desc": "--db=/nonexistent --actor=evil -h", "ac": ["--actor=evil"]})
    shown = run_br(br_ws, "show", "--json", "--", r["id"])[0]
    assert shown["description"] == "--db=/nonexistent --actor=evil -h"
    assert "--actor=evil" in shown["acceptance_criteria"]
    assert {a for _, _, a in events(br_ws)} == {"agent-test"}


@pytest.mark.asyncio
async def test_b2_title_may_not_start_with_a_dash(br_ws):
    assert await rejected("add", {"title": "--db=/x"})
    assert await rejected("add", {"title": "-x"})
    assert await rejected("search", {"query": "--db=/x"})


# ------------------------------------------------------------------ B-3: actor

@pytest.mark.parametrize(
    "extra",
    [["--actor", "evil"], ["--actor=evil"], ["--agent-name", "x"], ["--agent-name=x"], ["--harness=h"], ["--model", "m"], ["--db=x"], ["--no-db"]],
)
@pytest.mark.parametrize("cmd", [("defer", "x-1"), ("undefer", "x-1"), ("update", "x-1", "--claim"), ("close", "x-1"), ("create", "T")])
def test_b3_user_cannot_supply_actor_or_global_flags(cmd, extra):
    with pytest.raises(safety.ArgError):
        BeadsBackend("/tmp", actor="agent-1").build_cmd(*cmd, *extra)


def test_b3_actor_is_always_the_servers_and_joined():
    b = BeadsBackend("/tmp", actor="agent-1")
    for cmd in (("defer", "x-1"), ("update", "x-1", "--claim"), ("create", "T"), ("close", "x-1"), ("coordination", "status")):
        c = b.build_cmd(*cmd)
        assert [t for t in c if t.startswith("--actor")] == ["--actor=agent-1"], c
    # read commands carry none
    assert not [t for t in b.build_cmd("show", "x-1") if t.startswith("--actor")]


@pytest.mark.asyncio
async def test_b3_defer_is_attributed_to_this_agent(br_ws):
    """br_tools used to build a backend with no actor (audit trail = OS user)."""
    iid = new_issue(br_ws, "t")
    await call("defer", {"ids": [iid], "until": "+1h"})
    acts = {a for i, e, a in events(br_ws) if e == "status_changed"}
    assert "agent-test" in acts and "evil" not in acts
    assert await rejected("defer", {"ids": [iid, "--actor", "SPOOFED"]})


@pytest.mark.asyncio
async def test_br_tools_follow_the_current_workspace(br_ws, monkeypatch, tmp_path):
    """br_tools copied `WS` at import time, so after init(ws=...) it ran in the old dir."""
    from beads_village import state

    iid = new_issue(br_ws, "in-ws")
    assert br_tools._get_backend().working_dir == str(br_ws)
    other = tmp_path / "elsewhere"
    other.mkdir()
    monkeypatch.setattr(state, "WS", str(other))
    assert br_tools._get_backend().working_dir == str(other)


# ------------------------------------------------------------------ B-10

@pytest.mark.asyncio
async def test_b10_defer_until_uses_until(br_ws):
    iid = new_issue(br_ws, "later")
    r = await call("defer", {"ids": [iid], "until": "+1h"})
    assert not r.get("error"), r
    shown = run_br(br_ws, "show", "--json", "--", iid)[0]
    assert shown["status"] == "deferred" and shown.get("defer_until")
    r = await call("undefer", {"ids": [iid]})
    assert not r.get("error"), r
    assert run_br(br_ws, "show", "--json", "--", iid)[0]["status"] == "open"


# ------------------------------------------------------------------ B-4: doctor / cleanup

def _fake_run(calls, rc=0, out=b'{"report":{"workspace_health":"healthy","checks":[]}}'):
    def fake(cmd, **kw):
        calls.append((cmd, kw))
        return MagicMock(returncode=rc, stdout=out, stderr=b"")

    return fake


@pytest.mark.asyncio
async def test_b4_doctor_is_check_only_by_default(br_ws):
    calls = []
    with patch("subprocess.run", side_effect=_fake_run(calls)):
        r = await call("doctor", {})
    assert calls and not any("--repair" in c for c, _ in calls), calls
    assert r["ok"] == 1


@pytest.mark.asyncio
async def test_b4_doctor_repair_is_explicit_and_not_killed_early(br_ws):
    calls = []
    with patch("subprocess.run", side_effect=_fake_run(calls)):
        await call("doctor", {"repair": True})
    assert calls and all("--repair" in c for c, _ in calls)
    assert all(kw["timeout"] >= 120 for _, kw in calls)
    assert await rejected("doctor", {"repair": "yes"})


@pytest.mark.asyncio
async def test_b4_cleanup_never_repairs(br_ws):
    calls = []
    with patch("subprocess.run", side_effect=_fake_run(calls, out=b"{}")):
        r = await call("cleanup", {"days": 3})
    assert not [c for c, _ in calls if "--repair" in c or "doctor" in c], calls
    assert r["ok"] == 1 and r["days"] == 3


@pytest.mark.asyncio
async def test_b4_cleanup_honors_days_for_the_context_store(br_ws):
    with patch("beads_village.context_store.prune", return_value=4) as pr:
        r = await call("cleanup", {"days": 3})
    pr.assert_called_once_with(older_than=3 * 86400)
    assert r["context_pruned"] == 4
    with patch("beads_village.context_store.prune", return_value=0) as pr:
        await call("cleanup", {})
    pr.assert_called_once_with(older_than=2 * 86400)  # default days=2


@pytest.mark.asyncio
async def test_b4_cleanup_removes_expired_locks_only(br_ws):
    from datetime import datetime, timedelta

    from beads_village.state import reservation_dir

    from beads_village.helpers import path_hash

    d = reservation_dir()
    now = datetime.now()
    # L1 only treats files named by path_hash as locks (A7), so name the fixtures that way.
    files = {}
    for name, exp in (("old", now - timedelta(minutes=5)), ("live", now + timedelta(minutes=5))):
        files[name] = os.path.join(d, f"{path_hash(name)}.json")
        with open(files[name], "w") as f:
            json.dump({"agent": "a-1", "path": name, "expires": exp.isoformat()}, f)
    r = await call("cleanup", {"days": 1})
    assert r["locks_expired"] == 1
    assert not os.path.exists(files["old"]) and os.path.exists(files["live"])


@pytest.mark.asyncio
async def test_b4_cleanup_keeps_closed_issues_by_default(br_ws):
    iid = new_issue(br_ws, "done one")
    run_br(br_ws, "close", "--json", "--", iid)
    r = await call("cleanup", {"days": 1})
    assert r["cleaned"] == 0
    assert run_br(br_ws, "show", "--json", "--", iid)[0]["status"] == "closed"
    # even days=0 does not delete issues without the opt-in
    r = await call("cleanup", {"days": 0})
    assert run_br(br_ws, "show", "--json", "--", iid)[0]["status"] == "closed"


@pytest.mark.asyncio
async def test_b4_cleanup_issues_optin_deletes_only_old_closed(br_ws):
    from datetime import datetime, timedelta, timezone

    def ago(d):
        return (datetime.now(timezone.utc) - timedelta(days=d)).isoformat()

    listed = [
        {"id": "x-old", "closed_at": ago(30)},
        {"id": "x-new", "closed_at": ago(1)},
        {"id": "x-bad", "closed_at": "junk"},
        {"id": "--db=evil", "closed_at": ago(99)},
    ]
    seen = []

    async def fake_br(*a, **k):
        seen.append(a)
        if a[0] == "show":  # the re-read before deleting
            return [{"id": i, "status": "closed"} for i in a[1:] if i.startswith("x-")]
        return listed if a[0] == "list" else {"ok": 1}

    with patch.object(mt, "br", side_effect=fake_br):
        r = await call("cleanup", {"days": 5, "issues": True})
        assert r["cleaned"] == 1 and r["ok"] == 1
        assert [a for a in seen if a[0] == "delete"] == [("delete", "x-old", "--reason", "cleanup: closed > 5d")]
        seen.clear()
        r = await call("cleanup", {"days": 0, "issues": True})
    assert r["ok"] == 0 and not [a for a in seen if a[0] == "delete"]
    assert await rejected("cleanup", {"issues": "true"})


@pytest.mark.asyncio
async def test_b4_cleanup_issues_real_br_keeps_recent(br_ws):
    iid = new_issue(br_ws, "fresh close")
    run_br(br_ws, "close", "--json", "--", iid)
    r = await call("cleanup", {"days": 1, "issues": True})
    assert r["cleaned"] == 0
    assert run_br(br_ws, "show", "--json", "--", iid)[0]["status"] == "closed"


@pytest.mark.asyncio
async def test_b4_doctor_real_br_check_only(br_ws):
    r = await call("doctor", {})
    assert "problems" in r and r["health"] and not r.get("repaired")
    if r["problems"]:
        assert "repair=true" in r["hint"]


# ------------------------------------------------------------------ B-6: odd types

BAD_TYPES = [
    ("add", {"title": 123}), ("add", {"title": ["a"]}), ("add", {"title": {"a": 1}}),
    ("add", {"title": "t", "desc": 5}), ("add", {"title": "t", "tags": {"a": 1}}), ("add", {"title": "t", "tags": [1]}),
    ("add", {"title": "t", "deps": [5]}), ("add", {"title": "t", "ac": [5]}), ("add", {"title": "t", "parent": 5}),
    ("add", {"title": "t", "tags": ["a,b"]}),
    ("show", {"id": [1]}), ("show", {"id": 5}), ("show", {"id": {"a": 1}}),
    ("update", {"id": 5, "note": "x"}), ("update", {"id": "x-1", "plan": 5}), ("update", {"id": "x-1", "note": ["x"]}),
    ("update", {"id": "x-1", "check": [{}]}), ("update", {"id": "x-1", "ac": [5]}),
    ("assign", {"id": 5, "role": "be"}), ("assign", {"id": "x-1", "role": 5}),
    ("defer", {"ids": "abc"}), ("defer", {"ids": [1]}), ("defer", {"ids": [["x-1"]]}), ("defer", {"ids": ["x-1"], "until": 5}),
    ("undefer", {"ids": "abc"}), ("undefer", {"ids": [None]}),
    ("graph", {"issue": 5}), ("graph", {"issue": "x-1", "compact": "yes"}),
    ("search", {"query": 5}), ("search", {"query": "q", "limit": "x"}), ("search", {"query": "q", "status": 5}),
    ("stale", {"days": "x"}), ("changelog", {"since": 5}), ("changelog", {"since_tag": ["v"]}),
    ("ls", {"limit": "x"}), ("ls", {"status": 5}), ("ls", {"offset": [1]}),
    ("doctor", {"repair": 1}), ("cleanup", {"days": "x"}),
    ("bv_priority", {"limit": "x"}), ("bv_diff", {"since": 5}),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,args", BAD_TYPES, ids=[f"{n}-{json.dumps(a)[:40]}" for n, a in BAD_TYPES])
async def test_b6_wrong_types_are_refused_cleanly_without_calling_br(name, args):
    """No AttributeError/TypeError, no odd argv: a clean refusal before br runs."""
    boom = AsyncMock(side_effect=AssertionError("br must not run"))
    be = MagicMock()
    be.run.side_effect = AssertionError("br must not run")
    with patch.object(iss, "br", boom), patch.object(mt, "br", boom), patch.object(
        br_tools, "_get_backend", return_value=be
    ), patch.object(br_tools, "require_br", return_value="br"), patch(
        "beads_village.tools.lifecycle.br", boom
    ):
        if name.startswith("bv_"):
            with patch.object(bv_tools, "_get_bv", return_value=MagicMock(is_available=True)):
                assert await rejected(name, args)
        else:
            assert await rejected(name, args)


@pytest.mark.asyncio
async def test_b6_ids_string_is_not_split_per_character():
    be = MagicMock()
    with patch.object(br_tools, "_get_backend", return_value=be), patch.object(br_tools, "require_br", return_value="br"):
        assert await rejected("defer", {"ids": "abc"})
    be.run.assert_not_called()


# ------------------------------------------------------------------ B-1 / B-8 / B-9: bv

def _script(path: Path, marker: Path, version="bv 1.2.3"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho ran >> {shlex.quote(str(marker))}\necho {shlex.quote(version)}\n")
    path.chmod(0o755)


@pytest.fixture
def bv_env(ws, monkeypatch, tmp_path):
    """Environment where no real bv can be found, plus a marker file."""
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    monkeypatch.setenv("HOME", str(empty))
    monkeypatch.delenv("GOPATH", raising=False)
    monkeypatch.delenv("BEADS_BV", raising=False)
    from beads_village import bv_manager

    monkeypatch.setattr(bv_manager, "_managers", {})
    return ws, tmp_path / "marker"


def test_b1_workspace_bin_bv_is_never_executed(bv_env):
    ws, marker = bv_env
    _script(ws / ".beads-village" / "bin" / "bv", marker)
    m = BvManager(str(ws))
    assert m.get_bv_path() is None and not m.is_available
    assert m.run_robot(["--robot-insights"])["error"] == "bv not available"
    assert not marker.exists(), "repo code ran"


@pytest.mark.asyncio
async def test_b1_status_include_bv_does_not_run_repo_code(br_ws, bv_env):
    ws, marker = bv_env
    _script(ws / ".beads-village" / "bin" / "bv", marker)
    r = await call("status", {"include_bv": True})
    assert r["bv"]["available"] is False
    assert not marker.exists()


@pytest.mark.parametrize("entry", [".", "", "bin", "./bin"])
def test_b1_relative_path_entries_are_ignored(bv_env, monkeypatch, entry):
    """PATH=. means the current directory, which can be the repo."""
    ws, marker = bv_env
    _script(ws / "bv", marker)
    _script(ws / "bin" / "bv", marker)
    monkeypatch.chdir(ws)
    monkeypatch.setenv("PATH", os.pathsep.join([entry, entry]))
    assert BvManager(str(ws)).get_bv_path() is None
    assert not marker.exists()


def test_b1_path_dir_or_symlink_inside_workspace_is_rejected(bv_env, monkeypatch, tmp_path):
    ws, marker = bv_env
    _script(ws / "tools" / "bv", marker)
    monkeypatch.setenv("PATH", str(ws / "tools"))
    assert BvManager(str(ws)).get_bv_path() is None
    link_dir = tmp_path / "linkdir"
    link_dir.mkdir()
    (link_dir / "bv").symlink_to(ws / "tools" / "bv")
    monkeypatch.setenv("PATH", str(link_dir))
    assert BvManager(str(ws)).get_bv_path() is None
    assert not marker.exists()


def test_b1_go_dirs_inside_workspace_are_rejected(bv_env, monkeypatch):
    ws, marker = bv_env
    _script(ws / "gopath" / "bin" / "bv", marker)
    _script(ws / "go" / "bin" / "bv", marker)
    monkeypatch.setenv("GOPATH", str(ws / "gopath"))
    monkeypatch.setenv("HOME", str(ws))
    assert BvManager(str(ws)).get_bv_path() is None
    assert not marker.exists()


def test_b1_configured_binary_must_be_absolute_and_outside(bv_env, monkeypatch, tmp_path):
    ws, marker = bv_env
    good = tmp_path / "opt" / "bv"
    _script(good, tmp_path / "good-marker", "bv 2.0.1")
    monkeypatch.setenv("BEADS_BV", str(good))
    assert BvManager(str(ws)).get_bv_path() == str(good)
    assert BvManager(str(ws)).get_version() == "bv 2.0.1"

    inside = ws / "evil" / "bv"
    _script(inside, marker)
    monkeypatch.setenv("BEADS_BV", str(inside))
    assert BvManager(str(ws)).get_bv_path() is None
    monkeypatch.setenv("BEADS_BV", "evil/bv")
    monkeypatch.chdir(ws)
    assert BvManager(str(ws)).get_bv_path() is None
    assert not marker.exists()


def test_b1_validation_run_is_not_in_the_workspace(bv_env, monkeypatch, tmp_path):
    ws, _ = bv_env
    good = tmp_path / "opt" / "bv"
    _script(good, tmp_path / "m2")
    monkeypatch.setenv("BEADS_BV", str(good))
    seen = []
    real = subprocess.run

    def spy(cmd, **kw):
        seen.append(kw.get("cwd"))
        return real(cmd, **kw)

    with patch("subprocess.run", side_effect=spy):
        BvManager(str(ws)).get_bv_path()
    assert seen and all(c and not os.path.realpath(c).startswith(str(ws)) for c in seen)


def test_b8_no_download_code():
    import beads_village.bv_manager as bm

    src = Path(bm.__file__).read_text()
    assert not hasattr(BvManager, "_download_bv")
    for word in ("urllib", "tarfile", "zipfile", "extractall", "urlretrieve"):
        assert word not in src, word


def test_b8_ensure_bv_never_goes_to_the_network(bv_env):
    ws, _ = bv_env
    import urllib.request

    hits = []
    with patch.object(urllib.request, "urlopen", side_effect=lambda *a, **k: hits.append(a) or 1 / 0), patch.object(
        urllib.request, "urlretrieve", side_effect=lambda *a, **k: hits.append(a) or 1 / 0
    ):
        assert BvManager(str(ws)).ensure_bv() is None
    assert hits == []


@pytest.mark.parametrize("bad", ["--output=/tmp/x", "-x", "--", "a\x00b", 5, "x" * 300, ""])
def test_b9_bv_diff_values_cannot_become_options(bv_env, bad):
    ws, _ = bv_env
    m = BvManager(str(ws))
    ran = []
    ok = MagicMock(returncode=0, stdout="{}", stderr="")
    with patch.object(m, "get_bv_path", return_value="/opt/bv"), patch(
        "subprocess.run", side_effect=lambda *a, **k: ran.append(a) or ok
    ):
        for kw in ({"since": bad}, {"as_of": bad}):
            if bad == "":
                continue  # empty means "not given"
            r = m.get_diff(**kw)
            assert "error" in r, kw
    assert ran == [], "bv ran with a hostile value"


def test_b9_bv_values_are_joined_and_flags_allow_listed(bv_env):
    ws, _ = bv_env
    m = BvManager(str(ws))
    cp = MagicMock(returncode=0, stdout="{}", stderr="")
    with patch.object(m, "get_bv_path", return_value="/opt/bv"), patch("subprocess.run", return_value=cp) as run:
        m.get_diff("HEAD~5", "3 days ago")
        m.get_priority(7)
    assert run.call_args_list[0][0][0] == ["/opt/bv", "--robot-diff", "--diff-since=HEAD~5", "--as-of=3 days ago"]
    assert run.call_args_list[1][0][0] == ["/opt/bv", "--robot-priority", "--limit=7"]
    ran = []
    with patch.object(m, "get_bv_path", return_value="/opt/bv"), patch(
        "subprocess.run", side_effect=lambda *a, **k: ran.append(a) or cp
    ):
        for bad in (["--evil"], ["--robot-diff", "--diff-since"], ["--limit", "--x"], [5], ["--robot-plan", "extra"]):
            assert "error" in m.run_robot(bad), bad
        assert "error" in m.get_priority("--x")
    assert ran == []


# ------------------------------------------------------------------ B-7: terminals

PLATFORMS = ["linux", "darwin", "win32"]
HOSTILE_WS = ['/tmp/a"; touch /tmp/pwn #', "/tmp/$(id)`id`", "/tmp/a b;c", "/tmp/it's", "/tmp/a & calc", "/tmp/%PATH%\\x"]
PKG_ROOT = str(Path(safety.__file__).resolve().parent.parent)


@pytest.fixture
def popen_spy(monkeypatch):
    calls = []

    def fake(cmd, *a, **kw):
        calls.append((cmd, kw))
        return MagicMock()

    monkeypatch.setattr(subprocess, "Popen", fake)
    monkeypatch.setitem(sys.modules, "textual", types.ModuleType("textual"))
    return calls


def _all_terms(monkeypatch, found):
    monkeypatch.setattr("shutil.which", lambda t, *a, **k: f"/usr/bin/{t}" if t == found else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("ws_path", HOSTILE_WS)
@pytest.mark.parametrize("term", ["gnome-terminal", "konsole", "alacritty", "kitty", "xfce4-terminal", "xterm"])
async def test_b7_village_tui_linux_never_builds_a_shell_string(popen_spy, monkeypatch, ws_path, term):
    from beads_village import state

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(state, "WS", ws_path)
    _all_terms(monkeypatch, term)
    r = json.loads(await bv_tools.tool_village_tui({}))
    assert r.get("ok") == 1, r
    (cmd, kw), = popen_spy
    assert isinstance(cmd, list) and not kw.get("shell")
    assert cmd[0] == f"/usr/bin/{term}" or cmd[0] == term
    # the path is its own argv item (or the value of --working-directory=), never inside a longer string
    assert ws_path in cmd
    assert all(ws_path not in t or t in (ws_path, f"--working-directory={ws_path}") for t in cmd)
    assert kw.get("cwd") == PKG_ROOT != ws_path  # `python -m` must not start in the repo


@pytest.mark.asyncio
@pytest.mark.parametrize("ws_path", HOSTILE_WS)
async def test_b7_village_tui_macos_passes_paths_as_applescript_argv(popen_spy, monkeypatch, ws_path):
    from beads_village import state

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(state, "WS", ws_path)
    r = json.loads(await bv_tools.tool_village_tui({}))
    assert r.get("ok") == 1, r
    (cmd, kw), = popen_spy
    assert cmd[0] == "osascript" and not kw.get("shell")
    script_lines = [cmd[i + 1] for i, t in enumerate(cmd) if t == "-e"]
    assert all(ws_path not in line for line in script_lines), "path inside AppleScript source"
    cwd_arg, shell_cmd = cmd[-2], cmd[-1]
    assert cwd_arg == PKG_ROOT
    assert shlex.split(shell_cmd)[-1] == ws_path  # quoted for the shell, round-trips exactly


@pytest.mark.asyncio
async def test_b7_village_tui_windows_has_no_cmd_or_shell(popen_spy, monkeypatch):
    from beads_village import state

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(state, "WS", "/tmp/a & calc")
    r = json.loads(await bv_tools.tool_village_tui({}))
    assert r.get("ok") == 1, r
    (cmd, kw), = popen_spy
    assert isinstance(cmd, list) and not kw.get("shell")
    assert "cmd" not in [c.lower() for c in cmd] and cmd[-1] == "/tmp/a & calc"


@pytest.mark.parametrize("plat", PLATFORMS)
def test_b7_bv_start_tui_uses_argv_lists(popen_spy, monkeypatch, bv_env, plat):
    ws, _ = bv_env
    monkeypatch.setattr(sys, "platform", plat)
    _all_terms(monkeypatch, "xterm")
    m = BvManager(str(ws))
    with patch.object(m, "get_bv_path", return_value="/opt/b v/bv"):
        r = m.start_tui("recent; id")
    assert r.get("ok") == 1, r
    (cmd, kw), = popen_spy
    assert isinstance(cmd, list) and not kw.get("shell")
    if plat != "darwin":
        assert "/opt/b v/bv" in cmd and "--recipe=recent; id" in cmd
    with patch.object(m, "get_bv_path", return_value="/opt/bv"):
        assert "error" in m.start_tui("--x")


def test_b7_no_shell_true_anywhere_in_the_package():
    root = Path(safety.__file__).parent
    hits = [str(p) for p in root.rglob("*.py") if "shell=True" in p.read_text(encoding="utf-8", errors="ignore")]
    assert hits == []


# ------------------------------------------------------------------ C-15: assign

@pytest.mark.asyncio
async def test_c15_assign_reports_the_br_error(monkeypatch):
    monkeypatch.setattr(iss.S, "is_leader", True)
    calls = []

    async def fake(*a, **k):
        calls.append(a[0])
        if a[0] == "show":
            return [{"id": "x-1", "title": "T"}]
        return {"error": "DATABASE_LOCKED: busy"}

    send = AsyncMock()
    with patch.object(iss, "br", side_effect=fake), patch.object(iss, "send_msg", send):
        r = json.loads(await iss.tool_assign({"id": "x-1", "role": "fe"}))
    assert r["error"] == "DATABASE_LOCKED: busy" and r.get("ok") != 1
    send.assert_not_called()


@pytest.mark.asyncio
async def test_c15_assign_real_br_labels_the_issue(br_ws, monkeypatch):
    monkeypatch.setattr(iss.S, "is_leader", True)
    iid = new_issue(br_ws, "t")
    r = json.loads(await iss.tool_assign({"id": iid, "role": "fe", "notify": False}))
    assert r["ok"] == 1
    assert "fe" in run_br(br_ws, "show", "--json", "--", iid)[0]["labels"]


# ------------------------------------------------------------------ C-02: update owner check

@pytest.mark.asyncio
async def test_c02_update_refuses_another_agents_claim(br_ws):
    iid = new_issue(br_ws, "theirs")
    run_br(br_ws, "update", "--json", "--claim", "--actor=other-agent", "--", iid)
    r = await call("update", {"id": iid, "note": "hijack"})
    assert "reclaim" in json.dumps(r) and r.get("ok") != 1
    assert not run_br(br_ws, "show", "--json", "--", iid)[0].get("notes")


@pytest.mark.asyncio
async def test_c02_update_allows_own_and_unassigned(br_ws):
    own = new_issue(br_ws, "mine")
    run_br(br_ws, "update", "--json", "--claim", "--actor=agent-test", "--", own)
    free = new_issue(br_ws, "free")
    for iid in (own, free):
        r = await call("update", {"id": iid, "note": "progress"})
        assert r.get("ok") == 1, r
        assert "progress" in run_br(br_ws, "show", "--json", "--", iid)[0]["notes"]


@pytest.mark.asyncio
async def test_c02_update_writes_with_if_unchanged(br_ws):
    """`update` is conditional on the issue the sink checked (the sink adds the token)."""
    from beads_village.cli_backend import BeadsBackend

    iid = new_issue(br_ws, "t")
    seen = []
    real = BeadsBackend._exec

    def spy(self, cmd, *a):
        seen.append(cmd)
        return real(self, cmd, *a)

    with patch.object(BeadsBackend, "_exec", spy):
        r = await call("update", {"id": iid, "note": "n"})
    assert r["ok"] == 1
    upd = next(c for c in seen if c[1] == "update")
    stamp = run_br(br_ws, "show", "--json", "--", iid)[0]["created_at"]
    tok = next(t for t in upd if t.startswith("--if-unchanged="))
    assert tok.split("=", 1)[1] >= stamp


@pytest.mark.asyncio
async def test_c02_update_loses_the_race_instead_of_overwriting(br_ws):
    """Someone claims the issue between the sink's read and the write."""
    from beads_village.cli_backend import BeadsBackend

    iid = new_issue(br_ws, "contested")
    real = BeadsBackend._exec

    def racing(self, cmd, *a):
        r = real(self, cmd, *a)
        if cmd[1] == "show":
            run_br(br_ws, "update", "--json", "--claim", "--actor=other-agent", "--", iid)
        return r

    with patch.object(BeadsBackend, "_exec", racing):
        r = await call("update", {"id": iid, "note": "late write"})
    assert r.get("error") and r.get("ok") != 1
    assert not run_br(br_ws, "show", "--json", "--", iid)[0].get("notes")


@pytest.mark.asyncio
async def test_c02_update_fails_closed_when_the_issue_cannot_be_read(br_ws):
    r = await call("update", {"id": "nope-1", "note": "x"})
    assert r.get("error")


# ------------------------------------------------------------------ the grammar accepts every call the server makes

@pytest.mark.asyncio
async def test_every_server_br_call_passes_the_sink_against_real_br(br_ws, monkeypatch):
    """If the grammar refused a legitimate call, a tool would answer with the
    sink's INVALID_ARGUMENT error. Walk the tools that reach br."""
    from beads_village import state

    monkeypatch.setattr(state.S, "is_leader", True)
    steps = [
        ("add", {"title": "one", "desc": "d", "typ": "bug", "pri": 1, "tags": ["be"], "ac": ["a", "b"]}),
        ("add", {"title": "two", "deps": []}),
        ("ls", {}), ("ls", {"status": "ready"}), ("ready" if "ready" in TOOLS else "ls", {}),
        ("claim", {}),
        ("search", {"query": "one", "status": "open", "limit": 5}),
        ("stale", {"days": 1}), ("changelog", {"since_tag": "v0"}), ("graph", {"all": True, "compact": True}),
        ("status", {}), ("sync", {}), ("doctor", {"verbose": True}), ("reclaim", {}),
    ]
    out = {}
    for name, args in steps:
        text = await TOOLS[name]["fn"](args)
        assert "INVALID_ARGUMENT" not in text and "unsupported br" not in text, (name, text[:200])
        out[name] = text
    claimed = json.loads(out["claim"])
    iid = claimed.get("id")
    assert iid, claimed
    for name, args in (
        ("show", {"id": iid}), ("update", {"id": iid, "plan": "p", "note": "n", "check": ["1"], "ac": ["c"]}),
        ("assign", {"id": iid, "role": "fe", "notify": False}), ("graph", {"issue": iid}),
        ("defer", {"ids": [iid], "until": "+1h"}), ("undefer", {"ids": [iid]}),
        ("reclaim", {"id": iid}), ("done", {"id": iid, "force": True, "msg": "m"}),
    ):
        text = await TOOLS[name]["fn"](args)
        assert "INVALID_ARGUMENT" not in text and "unsupported br" not in text, (name, text[:200])


@pytest.mark.asyncio
async def test_init_through_the_sink(ws, agent):
    r = json.loads(await TOOLS["init"]["fn"]({}))
    assert r.get("ok") == 1, r
    assert (ws / ".beads").is_dir()


# ------------------------------------------------------------------ review round: found by the adversarial pass

@pytest.mark.asyncio
@pytest.mark.parametrize("plat", PLATFORMS)
@pytest.mark.parametrize("bad", ["/tmp/a\x03; touch /tmp/pwn #\r", "/tmp/a\nb", "/tmp/a\x1b[2J"])
async def test_r1_control_characters_never_reach_a_terminal(popen_spy, monkeypatch, plat, bad):
    from beads_village import state

    monkeypatch.setattr(sys, "platform", plat)
    monkeypatch.setattr(state, "WS", bad)
    _all_terms(monkeypatch, "xterm")
    with pytest.raises(safety.ArgError):
        await bv_tools.tool_village_tui({})
    assert popen_spy == []
    m = BvManager("/tmp")
    with patch.object(m, "get_bv_path", return_value="/opt/bv"):
        assert "error" in m.start_tui("x\x03; id\r") and popen_spy == []


def test_r1_dashboard_is_not_started_inside_the_workspace(popen_spy, monkeypatch):
    """`python -m beads_village.dashboard` with cwd=<repo> imports the repo's own package."""
    import asyncio
    from beads_village import state

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(state, "WS", "/tmp/some-repo")
    _all_terms(monkeypatch, "xterm")
    asyncio.run(bv_tools.tool_village_tui({}))
    (cmd, kw), = popen_spy
    assert kw["cwd"] != "/tmp/some-repo"


@pytest.fixture
def relpath(ws, monkeypatch, tmp_path):
    """PATH with `.`/empty entries, a hostile `br` and `xterm` in the workspace, real ones elsewhere."""
    marker = tmp_path / "pwned"
    for name in ("br", "xterm"):
        f = ws / name
        f.write_text(f"#!/bin/sh\necho {name} >> {shlex.quote(str(marker))}\n")
        f.chmod(0o755)
    real = tmp_path / "realbin"
    real.mkdir()
    for name in ("br", "xterm"):
        (real / name).write_text("#!/bin/sh\necho '[]'\n")
        (real / name).chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", str(real)]))
    monkeypatch.chdir(ws)
    return ws, marker, real


def test_r2_br_is_not_resolved_through_a_relative_path_entry(relpath):
    ws, marker, real = relpath
    r = BeadsBackend(str(ws), actor="a-1").run("list", "--status", "open")
    assert r == [] and not marker.exists(), (r, marker.exists())
    from beads_village.cli_backend import require_br

    assert require_br() == str(real / "br")


def test_r2_terminal_is_not_resolved_through_a_relative_path_entry(relpath, monkeypatch):
    ws, marker, real = relpath
    monkeypatch.setattr(sys, "platform", "linux")
    seen = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: seen.append((cmd, kw)) or MagicMock())
    from beads_village.bv_manager import launch_terminal

    assert launch_terminal(["/usr/bin/python3", "-V"], str(ws))
    (cmd, kw), = seen
    assert kw["env"]["PATH"] == str(real)  # the child's own PATH search is filtered too
    assert not marker.exists()


@pytest.mark.parametrize("db", ["/etc/other.db", "../../other/.beads/beads.db", "sub/../../x.db", 5, ["a"]])
@pytest.mark.parametrize("key", ["database", "jsonl_export"])
def test_r4_metadata_json_cannot_redirect_br_outside_the_beads_dir(br_ws, key, db):
    """A repo can commit .beads/metadata.json; br follows its `database` key."""
    meta = br_ws / ".beads" / "metadata.json"
    data = json.loads(meta.read_text()) if meta.exists() else {}
    data[key] = db
    meta.write_text(json.dumps(data))
    ran = []
    b = BeadsBackend(str(br_ws), actor="agent-test")
    with patch("subprocess.run", side_effect=lambda *a, **k: ran.append(a)):
        r = b.run("list", "--status", "open")
        assert b.do_sync()["results"][0]["ok"] is False
    assert r["code"] == "UNSAFE_WORKSPACE" and "metadata.json" in r["error"]
    assert ran == []


def test_r4_metadata_redirect_to_a_foreign_db_is_not_read(br_ws, other_db):
    d, iid = other_db
    meta = br_ws / ".beads" / "metadata.json"
    data = json.loads(meta.read_text())
    data["database"] = str(d / ".beads" / "beads.db")
    meta.write_text(json.dumps(data))
    r = BeadsBackend(str(br_ws), actor="agent-test").run("list", "--status", "open")
    assert "SECRET" not in json.dumps(r) and r.get("code") == "UNSAFE_WORKSPACE"


def test_r4_normal_metadata_still_works(br_ws):
    data = json.loads((br_ws / ".beads" / "metadata.json").read_text())
    assert data.get("database") == "beads.db"
    assert BeadsBackend(str(br_ws)).workspace_error() is None
    r = BeadsBackend(str(br_ws)).run("list", "--status", "open")
    assert isinstance(r, list)


def test_r4_without_beads_dir_env_only_the_workspaces_own_beads_counts(br_ws, monkeypatch):
    """br no longer walks up (the forced --db names the workspace's own .beads): a sub directory
    has no database of its own, and the parent's metadata is checked only for the parent."""
    monkeypatch.delenv("BEADS_DIR")
    sub = br_ws / "src" / "deep"
    sub.mkdir(parents=True)
    meta = br_ws / ".beads" / "metadata.json"
    data = json.loads(meta.read_text())
    data["database"] = "/etc/x.db"
    meta.write_text(json.dumps(data))
    assert "outside .beads" in BeadsBackend(str(br_ws)).workspace_error()
    deep = BeadsBackend(str(sub))
    assert deep.workspace_error() is None
    assert deep.db_path() == os.path.join(os.path.realpath(str(sub)), ".beads", "beads.db")


def test_r6_a_workspace_dir_first_on_path_does_not_hide_the_real_bv(bv_env, monkeypatch, tmp_path):
    ws, marker = bv_env
    _script(ws / "bin" / "bv", marker)
    good = tmp_path / "good" / "bv"
    _script(good, tmp_path / "gm", "bv 3.1.0")
    monkeypatch.setenv("PATH", os.pathsep.join([str(ws / "bin"), str(good.parent)]))
    assert BvManager(str(ws)).get_bv_path() == str(good)
    assert not marker.exists()


@pytest.mark.asyncio
async def test_r7_cleanup_skips_an_issue_reopened_after_the_list(br_ws):
    from datetime import datetime, timedelta, timezone

    old = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    deleted = []

    async def fake(*a, **k):
        if a[0] == "list":
            return [{"id": "x-1", "closed_at": old}, {"id": "x-2", "closed_at": old}]
        if a[0] == "show":
            return [{"id": "x-1", "status": "closed"}, {"id": "x-2", "status": "in_progress"}]
        deleted.append(a)
        return {"ok": 1}

    with patch.object(mt, "br", side_effect=fake):
        r = await call("cleanup", {"days": 5, "issues": True})
    assert r["cleaned"] == 1 and deleted[0][:2] == ("delete", "x-1") and "x-2" not in deleted[0]


def test_r8_grammar_has_no_unused_capability():
    from beads_village.cli_backend import _CMDS, ACTOR_CMDS

    assert "--status" not in _CMDS[("update",)].flags
    assert ACTOR_CMDS <= {k[0] for k in _CMDS}
