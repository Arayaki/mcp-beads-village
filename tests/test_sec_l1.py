"""Lane L1: workspace paths and file locks.

Findings: A1-A14, C-01, C-02, C-11, C-13, E3 (see docs/THREAT-MODEL.md).
Every test names its finding. Tests use the conftest fixtures only, so nothing
here can touch ~/.beads or ~/.beads-village.
"""

import asyncio
import json
import os
import random
import re
import stat
import subprocess
import sys
import threading
import time
import unicodedata
from datetime import datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from beads_village import dispatch
from beads_village.cli_backend import BeadsBackend
from beads_village import helpers
from beads_village import safety as sf
from beads_village import state as st
from beads_village.tools import lifecycle as lc
from beads_village.tools import reservations as res

_AGENT_MODULES = (
    "beads_village.state",
    "beads_village.tools.lifecycle",
    "beads_village.tools.context",
    "beads_village.tools.coordination",
    "beads_village.tools.maintenance",
    "beads_village.tools.messaging",
    "beads_village.tools.reservations",
)

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ------------------------------------------------------------------ helpers


def run(coro):
    return asyncio.run(coro)


def call(fn, args=None):
    return json.loads(run(fn(args or {})))


def as_agent(monkeypatch, name):
    for modname in _AGENT_MODULES:
        mod = __import__(modname, fromlist=["AGENT"])
        if hasattr(mod, "AGENT"):
            monkeypatch.setattr(mod, "AGENT", name)


def reserve(paths, **kw):
    return call(res.tool_reserve, {"paths": paths, **kw})


def listing():
    return call(res.tool_reservations)


def holders(path=None):
    return sorted((r["agent"], r["path"]) for r in listing() if path in (None, r["path"]))


def res_dir(ws):
    return ws / ".reservations"


def forge(ws, name, body, age=None, raw=False):
    """Write a hostile lock file the way a hostile repo would ship it."""
    d = res_dir(ws)
    d.mkdir(exist_ok=True)
    p = d / name
    p.write_text(body if raw else json.dumps(body))
    if age is not None:
        t = time.time() - age
        os.utime(p, (t, t))
    return p


def lock_body(path="src/a.py", agent="mallory", ttl=600, **kw):
    now = datetime.now()
    return {
        "path": path,
        "agent": agent,
        "reason": "x",
        "mode": "exclusive",
        "region": "",
        "created": now.isoformat(),
        "expires": (now + timedelta(seconds=ttl)).isoformat(),
        **kw,
    }


def expire_all(ws):
    for p in res_dir(ws).glob("*.json"):
        d = json.loads(p.read_text())
        d["expires"] = (datetime.now() - timedelta(seconds=5)).isoformat()
        p.write_text(json.dumps(d))


def br_mock(assignee=None, updated_at="2026-01-01T00:00:00Z", close=None):
    """Fake `br`: show -> one issue record, close -> `close` or ok."""
    calls = []

    async def fake(*args, **kw):
        calls.append(args)
        if args[0] == "show":
            issue = {"id": args[1], "status": "in_progress", "updated_at": updated_at}
            if assignee is not None:
                issue["assignee"] = assignee
            return [issue]
        if args[0] == "close":
            return close if close is not None else {"ok": 1}
        return {"ok": 1}

    m = AsyncMock(side_effect=fake)
    m.calls = calls
    return m


class sink_mock:
    """Fake `br` BELOW the owner check: patches `BeadsBackend._exec`, so the real sink (owner
    read, `--if-unchanged`) runs. `calls` holds the argv of every br call it let through."""

    def __init__(self, assignee=None, updated_at="2026-01-01T00:00:00Z", close=None, shown=None):
        self.calls = []

        def fake(backend, cmd, t, unwrap, report_nonzero):
            self.calls.append(cmd)
            if cmd[1] == "show":
                if shown is not None:
                    return shown
                issue = {"id": cmd[-1], "status": "in_progress", "updated_at": updated_at}
                if assignee is not None:
                    issue["assignee"] = assignee
                return [issue]
            if cmd[1] == "close":
                return close if close is not None else {"ok": 1}
            return {"ok": 1}

        self._patch = patch.object(BeadsBackend, "_exec", fake)

    def __enter__(self):
        self._patch.start()
        return self

    def __exit__(self, *a):
        self._patch.stop()


@pytest.fixture
def life(ws, agent, monkeypatch):
    """Patches around lifecycle so `done` / `init` run without a real br."""
    monkeypatch.setattr(lc, "send_msg", AsyncMock())
    monkeypatch.setattr(lc, "get_registry", MagicMock())
    monkeypatch.setattr(lc, "register_agent", lambda **k: {})
    return ws


@pytest.fixture(autouse=True)
def _tight_lock_wait(monkeypatch):
    # A hung lock must fail a test in a fraction of a second, not 5 s.
    monkeypatch.setattr(res, "LOCK_TIMEOUT", 0.3, raising=False)


# ============================================================== A1, A9, C-02: done


class TestDoneOwnsItsLocks:
    def test_a1_done_keeps_a_lock_it_lost_to_a_takeover(self, ws, agent, monkeypatch, life):
        """A1: A's lock expired, B took it over; A's done() must not delete B's lock."""
        assert reserve(["src/a.py"], ttl=5)["granted"] == ["src/a.py"]
        expire_all(ws)
        as_agent(monkeypatch, "agent-B")
        assert reserve(["src/a.py"])["granted"] == ["src/a.py"]
        as_agent(monkeypatch, agent)
        st.S.reserved_files = {"src/a.py"}  # A still believes it holds it
        with patch.object(lc, "br", br_mock(assignee=agent)):
            assert json.loads(run(lc.tool_done({"id": "x-1"})))["ok"] == 1
        assert holders() == [("agent-B", "src/a.py")]

    def test_a1_done_releases_its_own_exclusive_lock(self, ws, agent, life):
        reserve(["src/a.py", "src/b.py"])
        with patch.object(lc, "br", br_mock(assignee=agent)):
            run(lc.tool_done({"id": "x-1"}))
        assert holders() == []

    def test_a9_done_releases_its_shared_locks(self, ws, agent, life):
        """A9: shared-mode lock files (<h>_<agent>.json) were never removed."""
        assert reserve(["src/s.py"], mode="shared", region="function f")["granted"] == ["src/s.py"]
        with patch.object(lc, "br", br_mock(assignee=agent)):
            run(lc.tool_done({"id": "x-1"}))
        assert holders() == []

    def test_a9_done_leaves_other_agents_shared_lock_on_same_path(self, ws, agent, monkeypatch, life):
        as_agent(monkeypatch, "agent-B")
        reserve(["src/s.py"], mode="shared", region="function g")
        as_agent(monkeypatch, agent)
        st.S.reserved_files = set()
        reserve(["src/s.py"], mode="shared", region="function f")
        with patch.object(lc, "br", br_mock(assignee=agent)):
            run(lc.tool_done({"id": "x-1"}))
        assert holders() == [("agent-B", "src/s.py")]

    def test_a1_failed_close_keeps_locks(self, ws, agent, life):
        reserve(["src/a.py"])
        bad = br_mock(assignee=agent, close={"error": "boom", "code": "X"})
        with patch.object(lc, "br", bad):
            out = json.loads(run(lc.tool_done({"id": "x-1"})))
        assert "error" in out
        assert holders() == [(agent, "src/a.py")]
        assert st.S.reserved_files == {"src/a.py"}


class TestDoneOwnership:
    def test_c02_other_agents_issue_is_refused_and_not_closed(self, ws, agent, life):
        with sink_mock(assignee="agent-victim") as m:
            out = json.loads(run(lc.tool_done({"id": "x-1", "force": True})))
        assert out.get("ok") != 1
        assert "reclaim" in json.dumps(out)
        assert not any(c[1] == "close" for c in m.calls)

    def test_c02_refused_done_keeps_session_and_locks(self, ws, agent, life):
        reserve(["src/a.py"])
        st.S.issue = "x-1"
        with sink_mock(assignee="agent-victim"):
            run(lc.tool_done({"id": "x-1"}))
        assert st.S.issue == "x-1" and st.S.done == 0
        assert holders() == [(agent, "src/a.py")]

    def test_c02_own_and_unassigned_issues_close(self, ws, agent, life):
        for assignee in (agent, None, ""):
            with sink_mock(assignee=assignee) as m:
                assert json.loads(run(lc.tool_done({"id": "x-1"})))["ok"] == 1
            assert any(c[1] == "close" for c in m.calls)

    def test_c02_close_is_conditional_on_the_issue_we_checked(self, ws, agent, life):
        """The ownership check and the write must not race: close carries --if-unchanged."""
        with sink_mock(assignee=agent, updated_at="2026-05-05T05:05:05Z") as m:
            run(lc.tool_done({"id": "x-1"}))
        close = next(c for c in m.calls if c[1] == "close")
        assert "--if-unchanged=2026-05-05T05:05:05Z" in close

    def test_c02_issue_changed_between_show_and_close_is_an_error(self, ws, agent, life):
        err = {"error": "x-1 changed since you read it", "code": "UPDATE_PRECONDITION_FAILED"}
        st.S.issue = "x-1"
        with sink_mock(assignee=agent, close=err):
            out = json.loads(run(lc.tool_done({"id": "x-1"})))
        assert "error" in out and out.get("ok") != 1
        assert st.S.issue == "x-1"

    @pytest.mark.parametrize(
        "shown",
        [
            {"error": "ISSUE_NOT_FOUND"},  # br error payload
            [],  # nothing
            [{"status": "open"}],  # record without id
            [{"id": "x-1", "assignee": ["a"]}],  # forged type
            "weird",
        ],
    )
    def test_c02_unverifiable_issue_fails_closed(self, ws, agent, life, shown):
        """The first read (for the acceptance check) may pass; the sink's own read must still block."""
        with sink_mock(shown=shown) as m:
            out = json.loads(run(lc.tool_done({"id": "x-1"})))
        assert out.get("ok") != 1
        assert not any(c[1] == "close" for c in m.calls)

    def test_c02_hostile_issue_id_never_reaches_br(self, ws, agent, life):
        m = br_mock(assignee=agent)
        for bad in ("--db=/x", "../x", "a b", "", 5):
            with patch.object(lc, "br", m):
                try:
                    out = json.loads(run(lc.tool_done({"id": bad})))
                except sf.SafetyError:
                    continue
            assert out.get("ok") != 1
        assert m.calls == []

    def test_c02_real_br_other_agent_cannot_close(self, br_ws, monkeypatch):
        """End to end with the real br: A claims, B is refused, A closes."""
        import shutil

        if shutil.which("br") is None:
            pytest.skip("br is not installed")
        monkeypatch.setattr(lc, "send_msg", AsyncMock())
        monkeypatch.setattr(lc, "get_registry", MagicMock())
        as_agent(monkeypatch, "agent-A")
        created = run(lc.br("create", "l1 test issue"))
        issue_id = (created[0] if isinstance(created, list) else created)["id"]
        claimed = run(lc.br("update", issue_id, "--claim"))
        assert not (isinstance(claimed, dict) and claimed.get("error"))
        as_agent(monkeypatch, "agent-B")
        lc._backend = None
        out = json.loads(run(lc.tool_done({"id": issue_id, "force": True})))
        assert out.get("ok") != 1 and "reclaim" in json.dumps(out)
        shown = run(lc.br("show", issue_id))
        assert (shown[0] if isinstance(shown, list) else shown)["status"] != "closed"
        as_agent(monkeypatch, "agent-A")
        lc._backend = None
        assert json.loads(run(lc.tool_done({"id": issue_id})))["ok"] == 1


class TestLeaderIsNotATrustSignal:
    """C-11: init(leader=true) is self-granted; no check may depend on it."""

    def test_leader_gets_no_extra_lock_quota(self, ws, agent):
        st.S.is_leader = True
        cap = res.MAX_LOCKS_PER_AGENT
        for i in range(0, cap, 25):
            reserve([f"f{j}.py" for j in range(i, min(i + 25, cap))])
        out = reserve(["one-more.py"])
        assert out["granted"] == [] and out.get("errors")

    def test_leader_cannot_close_someone_elses_issue(self, ws, agent, life):
        st.S.is_leader = True
        with sink_mock(assignee="agent-victim"):
            assert json.loads(run(lc.tool_done({"id": "x-1"}))).get("ok") != 1


# ============================================================== A2, A3, A4: hostile stored locks


class TestGlobCannotPoisonOrStall:
    @pytest.mark.parametrize("pat", ["[z-a]", "src/[z-a]x", "[", "[]", "[!]", "a[b", "[a-", "[\\", "[[:alpha:]]"])
    def test_a2_invalid_stored_pattern_does_not_break_reserve(self, ws, agent, pat):
        forge(ws, "0123456789ab.json", lock_body(path=pat))
        assert reserve(["foo"])["granted"] == ["foo"]
        assert isinstance(listing(), list)
        assert isinstance(res.cleanup_expired_reservations(), int)

    @pytest.mark.parametrize("pat", ["[z-a]", "src/[z-a]x", "[c-a]/**"])
    def test_a2_invalid_range_is_refused_at_the_tool(self, ws, agent, pat):
        out = reserve([pat])
        assert out["granted"] == [] and out.get("errors")
        assert holders() == []

    def test_a3_stored_backtracking_pattern_is_fast(self, ws, agent):
        evil = "**?" * 10 + "#"
        forge(ws, "0123456789ab.json", lock_body(path=evil))
        t = time.monotonic()
        assert reserve(["src/beads_village/tools/reservations.py"])["granted"]
        assert time.monotonic() - t < 1.0

    def test_a3_many_stars_pattern_is_fast(self):
        t = time.monotonic()
        assert res.paths_overlap("*a" * 7 + "b", "a" * 40) is False
        assert res.glob_match("**/" * 7 + "z", "a/" * 100 + "y") is False
        # beyond the wildcard limit a stored pattern is not compiled: treated as overlapping
        assert res.paths_overlap("*a" * 9 + "b", "a" * 40) is True
        assert time.monotonic() - t < 0.5

    def test_a3_longest_allowed_inputs_stay_linear(self):
        pat = "*?" * 256  # 512 chars of wildcards (the cap is enforced at the tool)
        t = time.monotonic()
        res.paths_overlap(pat, "a" * 1000 + "/" + "b" * 20)
        assert time.monotonic() - t < 1.0

    def test_a3_too_many_wildcards_refused_at_the_tool(self, ws, agent):
        out = reserve(["*/" * 40 + "x"])
        assert out["granted"] == [] and out.get("errors")


GLOB_CASES = [
    # (pattern, path, overlaps)
    ("src/**", "src/a/b.py", True),
    ("src/**", "src", True),
    ("src/*", "src/a.py", True),
    ("src/*", "src/a/b.py", False),
    ("**/*.py", "a.py", True),
    ("**/*.py", "x/y/a.py", True),
    ("**/*.py", "a.pyc", True),  # `a.pyc` may be a directory holding x.py
    ("src/*.py", "src/a.pyc", False),
    ("a?c", "abc", True),
    ("a?c", "a/c", False),
    ("[a-c]x", "bx", True),
    ("[a-c]x", "dx", False),
    ("[!a-c]x", "dx", True),
    ("[!a-c]x", "bx", False),
    ("[^a-c]x", "dx", True),
    ("src/[ab]/*.py", "src/a/z.py", True),
    ("a[", "a[", True),
    ("**", "any/where/at/all", True),
    ("src/a*", "src/abc", True),
    ("src/a*", "src/b", False),
    ("*.md", "README.md", True),
    (".", "anything", True),
    ("src/auth/**", "src/auth/login.py", True),
    ("src/auth/**", "src/api/login.py", False),
]


@pytest.mark.parametrize("pattern,path,expected", GLOB_CASES)
def test_glob_semantics_are_kept(pattern, path, expected):
    assert res.paths_overlap(pattern, path) is expected
    assert res.paths_overlap(path, pattern) is expected


def _old_regex(pattern):
    """The pre-fix translation (classes left out), the reference for compat."""
    out, i = [], 0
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
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("".join(out) + r"\Z")


def test_new_matcher_agrees_with_the_old_regex_on_plain_globs():
    rnd = random.Random(7)
    for _ in range(4000):
        pat = "".join(rnd.choice("ab/**?") for _ in range(rnd.randint(1, 7)))
        txt = "".join(rnd.choice("ab/") for _ in range(rnd.randint(1, 8))).strip("/")
        if not txt or "//" in txt or txt.startswith("/") or "//" in pat or pat.startswith("/") or pat.endswith("/"):
            continue
        if not any(c in pat for c in "*?"):
            continue
        assert res.glob_match(pat, txt) is bool(_old_regex(pat).match(txt)), (pat, txt)


class TestForgedLockFiles:
    BODIES = [
        {"expires": "2099-01-01T00:00:00+00:00", "path": "a", "agent": "m"},  # tz-aware
        {"expires": 5, "path": "a", "agent": "m"},
        {"expires": 10**30, "path": "a", "agent": "m"},
        {"expires": float("1e300"), "path": "a", "agent": "m"},
        {"expires": True, "path": "a", "agent": "m"},
        {"expires": None, "path": "a", "agent": "m"},
        {"expires": ["x"], "path": "a", "agent": "m"},
        {"expires": "not a date", "path": "a", "agent": "m"},
        [1, 2],
        "str",
        5,
        None,
        {"path": 5, "agent": "m", "expires": "2099-01-01T00:00:00"},
        {"path": ["a"], "agent": "m", "expires": "2099-01-01T00:00:00"},
        {"path": "a", "agent": 7, "expires": "2099-01-01T00:00:00"},
        {"path": "a", "agent": {"x": 1}, "expires": "2099-01-01T00:00:00"},
        {"path": "a", "agent": "m", "mode": 5, "expires": "2099-01-01T00:00:00"},
        {"path": "a", "agent": "m", "mode": "weird", "expires": "2099-01-01T00:00:00"},
        {"path": "a", "agent": "m", "region": 5, "expires": "2099-01-01T00:00:00"},
        {"path": "a" * 100000, "agent": "m", "expires": "2099-01-01T00:00:00"},
        {"path": "a\x00b", "agent": "m", "expires": "2099-01-01T00:00:00"},
        {"path": "", "agent": "m", "expires": "2099-01-01T00:00:00"},
        {"path": "a", "agent": "m", "region": "x" * 10**6, "expires": "2099-01-01T00:00:00"},
        {},
    ]

    @pytest.mark.parametrize("body", BODIES)
    def test_a4_forged_body_never_raises_anywhere(self, ws, agent, body):
        forge(ws, "0123456789ab.json", body)
        assert reserve(["foo"])["granted"] == ["foo"]
        assert isinstance(listing(), list)
        assert isinstance(res.get_active_reservations(), list)
        assert isinstance(res.cleanup_expired_reservations(), int)
        assert res.check_reservation_conflict("zzz") is None
        # the callers that import these helpers
        from beads_village.tools import context  # noqa: F401
        assert isinstance(res.get_active_reservations(), list)

    @pytest.mark.parametrize(
        "raw",
        ["", "{", "[[[[" * 5000, '{"a":' * 5000, "\x00\x00", "NaN", '{"expires": NaN}', "\xff\xfe"],
    )
    def test_a4_garbage_file_content_never_raises(self, ws, agent, raw):
        forge(ws, "0123456789ab.json", raw, raw=True)
        assert reserve(["foo"])["granted"] == ["foo"]
        assert isinstance(listing(), list)

    def test_a4_forged_lock_cannot_be_permanent(self, ws, agent):
        """A far-future `expires` is bounded by the file's mtime (+ max ttl), so it ends."""
        forge(ws, "0123456789ab.json", lock_body(path="x", agent="mallory", ttl=10**9), age=2 * 3600)
        assert res.check_reservation_conflict("x") is None
        assert reserve(["x"])["granted"] == ["x"]

    def test_a4_fresh_forged_lock_still_conflicts_but_only_for_an_hour(self, ws, agent):
        forge(ws, "0123456789ab.json", lock_body(path="x", agent="mallory", ttl=10**9))
        assert reserve(["x"])["conflicts"]
        exp = datetime.fromisoformat(listing()[0]["expires"])
        assert exp <= datetime.now() + timedelta(seconds=3600 + 5)

    def test_a4_symlink_json_inside_dir_is_ignored(self, ws, agent, tmp_path):
        target = tmp_path / "outside.json"
        target.write_text(json.dumps(lock_body(path="x")))
        d = res_dir(ws)
        d.mkdir()
        os.symlink(target, d / "0123456789ab.json")
        assert reserve(["x"])["granted"] == ["x"]

    def test_a4_foreign_json_names_are_neither_read_nor_deleted(self, ws, agent):
        """A7: only files named like our locks are lock files; cleanup leaves the rest alone."""
        keep = forge(ws, "keep.json", lock_body(path="x", ttl=-100))
        assert reserve(["x"])["granted"] == ["x"]
        res.cleanup_expired_reservations()
        assert keep.exists()

    def test_a4_directory_named_like_a_lock_is_skipped(self, ws, agent):
        d = res_dir(ws)
        d.mkdir()
        (d / "0123456789ab.json").mkdir()
        assert reserve(["foo"])["granted"] == ["foo"]
        assert isinstance(listing(), list)

    def test_a4_init_survives_forged_locks(self, ws, agent, life):
        forge(ws, "0123456789ab.json", {"expires": "2099-01-01T00:00:00+00:00", "path": "a", "agent": "m"})
        forge(ws, "0123456789ac.json", [1, 2])
        with patch.object(lc, "br", AsyncMock(return_value={"ok": 1})):
            out = json.loads(run(lc.tool_init({})))
        assert out["ok"] == 1


# ============================================================== A5: caps


class TestReserveCaps:
    @pytest.mark.parametrize("ttl", [10**9, 3601, 0, -5, "abc", True, 1e12, [1], {"a": 1}, float("nan")])
    def test_a5_bad_ttl_is_refused_with_nothing_held(self, ws, agent, ttl):
        out = reserve(["."], ttl=ttl)
        assert out.get("error") or out.get("errors")
        assert out.get("granted", []) == []
        assert holders() == []

    def test_a5_ttl_none_means_default(self, ws, agent):
        assert reserve(["a.py"], ttl=None)["granted"] == ["a.py"]

    def test_a5_ttl_limits_are_inclusive(self, ws, agent):
        assert reserve(["a.py"], ttl=1)["granted"] == ["a.py"]
        assert reserve(["b.py"], ttl=3600)["granted"] == ["b.py"]

    @pytest.mark.parametrize("n", [51, 1000])
    def test_a5_too_many_paths_in_one_call(self, ws, agent, n):
        out = reserve([f"f{i}.py" for i in range(n)])
        assert out.get("error") and holders() == []

    @pytest.mark.parametrize("paths", [[], [""], [5], [None], [["a"]], [{"a": 1}], "a.py", 5, None, {"a": 1}])
    def test_a5_bad_paths_never_raise(self, ws, agent, paths):
        out = call(res.tool_reserve, {"paths": paths})
        assert isinstance(out, dict)
        assert out.get("granted", []) == [] or paths == "a.py"

    def test_a5_per_agent_total_cap(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCKS_PER_AGENT", 5, raising=False)
        assert len(reserve([f"f{i}.py" for i in range(5)])["granted"]) == 5
        out = reserve(["extra.py"])
        assert out["granted"] == [] and out.get("errors")
        # refreshing a path we already hold is not a new lock
        assert reserve(["f0.py"])["granted"] == ["f0.py"]
        # another agent has its own quota
        as_agent(monkeypatch, "agent-B")
        assert reserve(["other.py"])["granted"] == ["other.py"]

    def test_a5_cap_frees_up_after_release(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCKS_PER_AGENT", 2, raising=False)
        reserve(["a.py", "b.py"])
        assert reserve(["c.py"])["granted"] == []
        call(res.tool_release, {"paths": ["a.py"]})
        assert reserve(["c.py"])["granted"] == ["c.py"]

    def test_a5_cap_counts_only_active_locks(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCKS_PER_AGENT", 2, raising=False)
        reserve(["a.py", "b.py"])
        expire_all(ws)
        assert reserve(["c.py", "d.py"])["granted"] == ["c.py", "d.py"]

    def test_a5_wildcard_everything_is_refused_but_wide_locks_stay_within_the_cap(self, ws, agent, monkeypatch):
        """P3-1 (round 6): `.` and `**` lock the whole workspace and are refused (test_sec_r6.py).
        No leader gate; a wide-but-not-total lock is still bounded by the cap and the ttl."""
        assert reserve(["**"], ttl=60)["granted"] == []
        assert reserve(["**/*.py"], ttl=60)["granted"] == []  # round 8: must start at a directory
        assert reserve(["src/**/*.py"], ttl=60)["granted"] == ["src/**/*.py"]

    def test_a5_schema_bounds_hold_on_the_public_path(self, ws, agent):
        out = run(dispatch.call_tool("reserve", {"paths": ["."], "ttl": 10**9}))
        assert not out.ok
        out = run(dispatch.call_tool("reserve", {"paths": [f"f{i}" for i in range(51)]}))
        assert not out.ok

    def test_a5_flood_of_lock_files_fails_closed(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCK_FILES", 20, raising=False)
        for i in range(30):
            forge(ws, f"{i:012x}.json", lock_body(path=f"p{i}", agent="mallory"))
        with pytest.raises(res.TooManyLocks):  # cannot see every lock: refuse, do not guess
            reserve(["zzz"])
        out = run(dispatch.call_tool("reserve", {"paths": ["zzz"]}))
        assert not out.ok and "too many lock files" in out.text
        assert isinstance(listing(), list)  # reads stay available


# ============================================================== A6, C-01, C-13, E3: init


@pytest.fixture
def init_env(ws, agent, life, monkeypatch):
    monkeypatch.setattr(lc, "br", AsyncMock(return_value={"ok": 1}))
    outside = ws.parent / "outside"
    outside.mkdir()
    return ws, outside


def init(**args):
    return json.loads(run(lc.tool_init(args)))


def snapshot():
    return (st.WS, st.TEAM, st.S.role, st.S.is_leader)


class TestInitDoesNotMoveStateOnFailure:
    def test_a6_e3_missing_workspace_leaves_ws_and_creates_nothing(self, init_env):
        ws, outside = init_env
        before = snapshot()
        target = str(outside / "nonexist" / "deep" / "dir")
        out = init(ws=target, team="other", role="be", leader=True)
        assert "error" in out and out.get("ok") != 1
        assert snapshot() == before
        assert not os.path.exists(outside / "nonexist")
        # the next tool call must not create the dir tree either
        reserve(["a.py"])
        assert not os.path.exists(outside / "nonexist")

    def test_e3_through_the_server_nothing_is_created(self, init_env):
        ws, outside = init_env
        from beads_village.server import handle_request

        target = outside / "nonexist"
        req = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "init", "arguments": {"ws": str(target)}}}
        run(handle_request(req))
        run(handle_request({**req, "id": 2, "params": {"name": "ls", "arguments": {}}}))
        assert not target.exists()
        assert st.WS == str(ws)

    def test_c13_ws_outside_the_allowed_roots_is_refused(self, init_env):
        ws, outside = init_env
        before = snapshot()
        out = init(ws=str(outside))
        assert "error" in out and snapshot() == before
        assert not (outside / ".beads").exists() and not (outside / ".mail").exists()

    @pytest.mark.parametrize("bad", ["/", "/etc", "/proc", "a\x00b", "x" * 5000, "..", "../..", "~"])
    def test_c13_hostile_ws_values(self, init_env, bad):
        before = snapshot()
        try:
            out = init(ws=bad)
        except sf.SafetyError:
            out = {"error": 1}
        assert out.get("ok") != 1 and snapshot() == before

    def test_c13_symlink_out_of_root_is_refused(self, init_env):
        ws, outside = init_env
        os.symlink(outside, ws / "link")
        before = snapshot()
        assert "error" in init(ws=str(ws / "link"))
        assert snapshot() == before and not (outside / ".mail").exists()

    def test_c13_dotdot_out_of_root_is_refused(self, init_env):
        ws, outside = init_env
        assert "error" in init(ws=str(ws / ".." / "outside"))
        assert not (outside / ".mail").exists()

    def test_c13_file_is_not_a_workspace(self, init_env):
        ws, _ = init_env
        (ws / "f").write_text("x")
        assert "error" in init(ws=str(ws / "f"))

    def test_c13_subdir_of_the_startup_workspace_is_allowed(self, init_env):
        ws, _ = init_env
        (ws / "sub").mkdir()
        out = init(ws=str(ws / "sub"))
        assert out["ok"] == 1 and st.WS == os.path.realpath(ws / "sub")
        assert (ws / "sub" / ".reservations").is_dir()

    def test_c13_allowed_ws_env_adds_a_root(self, init_env, monkeypatch):
        ws, outside = init_env
        monkeypatch.setenv("BEADS_ALLOWED_WS", str(outside))
        assert init(ws=str(outside))["ok"] == 1
        assert st.WS == os.path.realpath(outside)

    def test_c13_allow_any_env_is_the_escape_hatch(self, init_env, monkeypatch):
        ws, outside = init_env
        monkeypatch.setenv("BEADS_ALLOW_ANY_WS", "1")
        assert init(ws=str(outside))["ok"] == 1

    def test_a6_failed_br_init_rolls_state_back(self, init_env, monkeypatch):
        ws, _ = init_env
        (ws / "sub").mkdir()
        monkeypatch.setattr(lc, "br", AsyncMock(return_value={"error": "br exploded"}))
        before = snapshot()
        out = init(ws=str(ws / "sub"), team="newteam", role="fe", leader=True)
        assert "error" in out and snapshot() == before

    def test_a6_unsafe_directory_during_init_rolls_state_back(self, init_env):
        ws, _ = init_env
        (ws / "sub").mkdir()
        os.symlink(ws.parent / "outside", ws / "sub" / ".reservations")
        before = snapshot()
        out = init(ws=str(ws / "sub"), team="newteam")
        assert "error" in out and snapshot() == before

    def test_a6_success_sets_everything_once(self, init_env):
        ws, _ = init_env
        out = init(team="alpha", role="FE ", leader=True)
        assert out["ok"] == 1 and out["team"] == "alpha"
        assert st.TEAM == "alpha" and st.S.role == "fe" and st.S.is_leader is True


class TestTeamNames:
    @pytest.mark.parametrize(
        "bad",
        ["../outside/pwn", "/tmp/x/abs", "..", ".", "a/b", "a\\b", "-x", ".hidden", "a..b", "x" * 65, "a b", "a\nb", "a\x00b", "é"],
    )
    def test_c01_init_refuses_path_like_team_names(self, init_env, bad):
        ws, outside = init_env
        before = snapshot()
        try:
            out = init(team=bad)
        except sf.SafetyError:
            out = {"error": 1}
        assert out.get("ok") != 1 and snapshot() == before
        assert not (ws / "village-base" / ".." / "outside" / "pwn").exists()

    def test_c01_state_never_builds_a_path_from_a_bad_team(self, ws):
        base = st.BEADS_VILLAGE_BASE
        for bad in ("../../escape", "/tmp/abs-team", "..", "a/b", ""):
            for fn in (st.global_mail_dir, st.agent_registry_dir, st.global_mail_db_path):
                with patch.object(st, "TEAM", bad):
                    with pytest.raises(sf.SafetyError):
                        fn()
        assert not os.path.exists(os.path.join(base, "..", "escape"))
        assert not os.path.exists("/tmp/abs-team")

    def test_c01_team_dir_is_inside_the_base_and_private(self, ws):
        d = st.team_dir("alpha")
        assert d == os.path.join(st.BEADS_VILLAGE_BASE, "alpha")
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700

    def test_c01_invalid_beads_team_env_falls_back_to_default(self, tmp_path):
        env = {**os.environ, "BEADS_TEAM": "../../escape", "PYTHONPATH": REPO}
        out = subprocess.run(
            [sys.executable, "-c", "import beads_village.state as s; print(s.TEAM)"],
            env=env, capture_output=True, text=True, cwd=str(tmp_path),
        )
        assert out.stdout.strip() == "default"

    def test_c01_available_teams_lists_only_valid_real_directories(self, ws):
        base = st.BEADS_VILLAGE_BASE
        os.makedirs(os.path.join(base, "good"))
        os.makedirs(os.path.join(base, "bad name"))
        os.makedirs(os.path.join(base, ".hidden"))
        os.symlink(str(ws.parent), os.path.join(base, "link"))
        assert st.get_available_teams() == ["good"]


# ============================================================== A7, A13: private directories


class TestPrivateDirectories:
    def test_a7_symlinked_reservations_dir_is_refused(self, ws, agent):
        victim = ws.parent / "victim"
        victim.mkdir()
        (victim / "keep.json").write_text(json.dumps(lock_body(path="k", ttl=-100)))
        os.symlink(victim, ws / ".reservations")
        for fn in (
            lambda: reserve(["a.py"]),
            lambda: listing(),
            lambda: res.cleanup_expired_reservations(),
            lambda: call(res.tool_release, {"paths": ["a.py"]}),
        ):
            try:
                fn()
            except sf.SafetyError:
                pass
        assert sorted(p.name for p in victim.iterdir()) == ["keep.json"]

    def test_a7_symlinked_mail_dir_is_refused(self, ws, agent):
        victim = ws.parent / "victim2"
        victim.mkdir()
        os.symlink(victim, ws / ".mail")
        with pytest.raises(sf.UnsafePath):
            st.mail_dir()
        # the databases no longer live in the repo at all
        assert not st.mail_db_path().startswith(str(ws))
        assert list(victim.iterdir()) == []

    def test_a7_symlinked_team_dir_is_refused(self, ws):
        victim = ws.parent / "victim3"
        victim.mkdir()
        os.makedirs(st.BEADS_VILLAGE_BASE)
        os.symlink(victim, os.path.join(st.BEADS_VILLAGE_BASE, "t1"))
        with patch.object(st, "TEAM", "t1"):
            with pytest.raises(sf.UnsafePath):
                st.global_mail_dir()
            with pytest.raises(sf.UnsafePath):
                st.agent_registry_dir()
        assert list(victim.iterdir()) == []

    def test_a7_symlinked_team_subdir_is_refused(self, ws):
        victim = ws.parent / "victim4"
        victim.mkdir()
        os.makedirs(os.path.join(st.BEADS_VILLAGE_BASE, "t2"))
        os.symlink(victim, os.path.join(st.BEADS_VILLAGE_BASE, "t2", "mail"))
        with patch.object(st, "TEAM", "t2"):
            with pytest.raises(sf.UnsafePath):
                st.global_mail_dir()

    def test_a7_file_where_a_directory_should_be(self, ws):
        (ws / ".reservations").write_text("x")
        with pytest.raises(sf.UnsafePath):
            st.reservation_dir()

    def test_a7_reserve_reports_the_refusal_through_dispatch(self, ws, agent):
        os.symlink(ws.parent, ws / ".reservations")
        out = run(dispatch.call_tool("reserve", {"paths": ["a.py"]}))
        assert not out.ok and "error" in json.loads(out.text)
        assert list(ws.parent.glob(".lock")) == []

    def test_a7_missing_workspace_is_not_created(self, ws):
        gone = ws / "gone" / "deeper"
        with patch.object(st, "WS", str(gone)):
            with pytest.raises(OSError):
                st.reservation_dir()
        assert not gone.exists()

    def test_a13_directories_are_0700_and_files_0600(self, ws, agent):
        reserve(["a.py"])
        reserve(["s.py"], mode="shared", region="function f")
        st.mail_dir()
        st.global_mail_dir()
        st.agent_registry_dir()
        for d in (ws / ".reservations", ws / ".mail", st.team_dir(), os.path.join(st.team_dir(), "mail"),
                  os.path.join(st.team_dir(), "agents")):
            assert stat.S_IMODE(os.stat(d).st_mode) == 0o700, d
        for p in (ws / ".reservations").iterdir():
            assert stat.S_IMODE(p.stat().st_mode) == 0o600, p

    def test_a13_existing_loose_directories_are_tightened(self, ws, agent):
        for name in (".reservations", ".mail"):
            (ws / name).mkdir(mode=0o755)
            os.chmod(ws / name, 0o755)
        os.makedirs(os.path.join(st.BEADS_VILLAGE_BASE, "test-team", "mail"), mode=0o755)
        os.chmod(os.path.join(st.BEADS_VILLAGE_BASE, "test-team"), 0o755)
        os.chmod(os.path.join(st.BEADS_VILLAGE_BASE, "test-team", "mail"), 0o755)
        st.reservation_dir(), st.mail_dir(), st.global_mail_dir()
        for d in (ws / ".reservations", ws / ".mail", st.team_dir(), os.path.join(st.team_dir(), "mail")):
            assert stat.S_IMODE(os.stat(d).st_mode) == 0o700, d

    def test_a13_existing_loose_lock_files_are_tightened_on_write(self, ws, agent):
        reserve(["a.py"])
        f = next((ws / ".reservations").glob("*.json"))
        os.chmod(f, 0o644)
        reserve(["a.py"])  # refresh rewrites the file
        assert stat.S_IMODE(f.stat().st_mode) == 0o600


# ============================================================== A8, A14: locking


def _hold_lock(ws):
    """Hold the reservation lock like another process would. Returns a release()."""
    st.reservation_dir()
    fd = os.open(str(ws / ".reservations" / ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX)

    def release():
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    return release


def _in_thread(fn, timeout=3.0):
    box = {}

    def target():
        try:
            box["out"] = fn()
        except BaseException as e:  # noqa: BLE001
            box["err"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(timeout)
    return t, box


@pytest.mark.skipif(sys.platform == "win32", reason="flock based")
class TestLocking:
    def test_a8_cleanup_does_not_delete_while_someone_holds_the_lock(self, ws, agent):
        reserve(["a.py"])
        expire_all(ws)
        f = next((ws / ".reservations").glob("*.json"))
        release = _hold_lock(ws)
        try:
            t, box = _in_thread(res.cleanup_expired_reservations)
            t.join(3)
            assert f.exists()  # read-check-delete only happens under the lock
        finally:
            release()
        t.join(3)
        assert not t.is_alive()

    def test_a8_release_does_not_delete_while_someone_holds_the_lock(self, ws, agent):
        reserve(["a.py"])
        f = next((ws / ".reservations").glob("*.json"))
        release = _hold_lock(ws)
        try:
            t, box = _in_thread(lambda: run(res.tool_release({"paths": ["a.py"]})))
            t.join(3)
            assert f.exists()
        finally:
            release()
        t.join(3)

    def test_a8_cleanup_never_deletes_a_lock_that_was_refreshed(self, ws, agent, monkeypatch):
        """The file is re-read under the lock: a fresh lock at the same name survives."""
        reserve(["a.py"])
        expire_all(ws)
        real_notify = res._notify
        taken = []

        def takeover(*a, **k):
            return real_notify(*a, **k)

        monkeypatch.setattr(res, "_notify", takeover)
        # B takes the expired lock over; cleanup must see the live lock, not the stale read
        as_agent(monkeypatch, "agent-B")
        assert reserve(["a.py"])["granted"] == ["a.py"]
        assert res.cleanup_expired_reservations() == 0
        assert holders() == [("agent-B", "a.py")]

    def test_a8_concurrent_reserves_have_one_winner(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "LOCK_TIMEOUT", 10.0)
        results = []

        def worker(name):
            def go():
                ok, _ = res.try_atomic_reserve("hot.py", lock_body(path="hot.py", agent=name))
                results.append((name, ok))
            return go

        threads = [threading.Thread(target=worker(f"agent-{i}")) for i in range(8)]
        [t.start() for t in threads]
        [t.join(10) for t in threads]
        assert sum(ok for _, ok in results) == 1

    def test_a14_a_busy_lock_is_a_retryable_error_not_a_hang(self, ws, agent):
        release = _hold_lock(ws)
        try:
            t, box = _in_thread(lambda: run(dispatch.call_tool("reserve", {"paths": ["a.py"]})))
            t.join(3)
            assert not t.is_alive(), "reserve hung on a busy lock"
            out = box["out"]
            assert not out.ok and "try again" in out.text
        finally:
            release()
        assert holders() == []

    def test_a14_reads_do_not_wait_for_the_lock(self, ws, agent):
        reserve(["a.py"])
        release = _hold_lock(ws)
        try:
            t, box = _in_thread(listing)
            t.join(3)
            assert not t.is_alive() and box["out"][0]["path"] == "a.py"
        finally:
            release()

    def test_a14_lock_is_released_after_an_error_inside(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "_notify", lambda *a, **k: None)
        with patch.object(res, "write_atomic", side_effect=OSError("disk full"), create=True):
            reserve(["a.py"])
        assert reserve(["b.py"])["granted"] == ["b.py"]

    def test_a14_lock_file_is_private_and_symlink_safe(self, ws, agent, tmp_path):
        d = ws / ".reservations"
        d.mkdir()
        target = tmp_path / "victim-lock"
        target.write_text("x")
        os.symlink(target, d / ".lock")
        with pytest.raises(sf.SafetyError):
            run(res.tool_reserve({"paths": ["a.py"]}))
        assert target.read_text() == "x"


# ============================================================== A10, A11, A12: identity of a lock


class TestLockIdentity:
    def test_a10_path_hash_is_the_wide_digest(self):
        h = helpers.path_hash("src/foo.py")
        assert len(h) == 32 and re.fullmatch(r"[0-9a-f]{32}", h)
        import hashlib

        assert h == hashlib.sha256(b"src/foo.py").hexdigest()[:32]

    def test_a10_distinct_paths_have_distinct_hashes(self):
        assert len({helpers.path_hash(f"f{i}") for i in range(5000)}) == 5000

    def test_a10_legacy_lock_names_still_count(self, ws, agent):
        """A lock written by the old version (12 hex name) still blocks."""
        forge(ws, "0123456789ab.json", lock_body(path="a.py", agent="mallory"))
        assert reserve(["a.py"])["conflicts"]

    def test_a11_symlink_alias_conflicts_with_the_real_path(self, ws, agent, monkeypatch):
        (ws / "real").mkdir()
        os.symlink(ws / "real", ws / "lnk")
        assert reserve(["real/x.py"])["granted"] == ["real/x.py"]
        as_agent(monkeypatch, "agent-B")
        out = reserve(["lnk/x.py"])
        assert out["granted"] == [] and out["conflicts"]

    def test_a11_symlink_alias_of_a_file(self, ws, agent, monkeypatch):
        (ws / "f.py").write_text("x")
        os.symlink(ws / "f.py", ws / "alias.py")
        reserve(["f.py"])
        as_agent(monkeypatch, "agent-B")
        assert reserve(["alias.py"])["conflicts"]

    def test_a11_glob_under_a_symlinked_dir(self, ws, agent, monkeypatch):
        (ws / "real").mkdir()
        os.symlink(ws / "real", ws / "lnk")
        reserve(["lnk/**"])
        as_agent(monkeypatch, "agent-B")
        assert reserve(["real/a.py"])["conflicts"]

    def test_a11_symlink_out_of_the_workspace_is_refused(self, ws, agent):
        os.symlink("/etc", ws / "lnk2")
        out = reserve(["lnk2/passwd"])
        assert out["granted"] == [] and out["errors"]
        out = reserve(["lnk2/**"])
        assert out["granted"] == [] and out["errors"]

    def test_a11_symlink_loop_and_dangling_do_not_raise(self, ws, agent):
        os.symlink("b", ws / "a")
        os.symlink("a", ws / "b")
        os.symlink("nowhere", ws / "dangling")
        for p in ("a/x", "dangling", "a"):
            out = reserve([p])
            assert isinstance(out, dict)

    def test_a11_unicode_forms_are_one_lock(self, ws, agent, monkeypatch):
        nfc = unicodedata.normalize("NFC", "caf\u00e9.py")
        nfd = unicodedata.normalize("NFD", nfc)
        assert nfc != nfd
        reserve([nfc])
        as_agent(monkeypatch, "agent-B")
        assert reserve([nfd])["conflicts"]

    def test_a11_case_insensitive_filesystems_fold_case(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "_FOLD_CASE", True, raising=False)
        monkeypatch.setattr(helpers, "_FOLD_CASE", True, raising=False)
        reserve(["Src/A.py"])
        as_agent(monkeypatch, "agent-B")
        assert reserve(["src/a.py"])["conflicts"]

    def test_a11_case_matters_on_case_sensitive_filesystems(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "_FOLD_CASE", False, raising=False)
        reserve(["Src/A.py"])
        as_agent(monkeypatch, "agent-B")
        assert reserve(["src/a.py"])["granted"] == ["src/a.py"]

    def test_a11_single_star_does_not_cross_directories_by_design(self, ws, agent, monkeypatch):
        """Not a bug: `src/*` is one level, like a shell. A directory lock `src` covers the tree."""
        reserve(["src/*"])
        as_agent(monkeypatch, "agent-B")
        assert reserve(["src/sub/x.py"])["granted"] == ["src/sub/x.py"]
        assert reserve(["src"])["conflicts"]

    def test_a12_relative_ws_is_made_absolute_once(self, tmp_path):
        (tmp_path / "rel").mkdir()
        env = {**os.environ, "BEADS_WS": "rel", "PYTHONPATH": REPO}
        out = subprocess.run(
            [sys.executable, "-c", "import beads_village.state as s; print(s.WS)"],
            env=env, capture_output=True, text=True, cwd=str(tmp_path),
        )
        assert out.stdout.strip() == str(tmp_path / "rel")

    def test_a12_normalize_path_with_a_relative_ws(self, ws, monkeypatch):
        monkeypatch.chdir(ws)
        monkeypatch.setattr(st, "WS", ".")
        assert helpers.normalize_path("a.py") == "a.py"
        assert helpers.normalize_path("sub/../b.py") == "b.py"
        with pytest.raises(ValueError):
            helpers.normalize_path("../x")

    def test_a12_root_workspace_works(self, monkeypatch):
        monkeypatch.setattr(st, "WS", "/")
        assert helpers.normalize_path("etc/passwd") == "etc/passwd"
        assert helpers.normalize_path("/etc/passwd") == "etc/passwd"

    @pytest.mark.parametrize(
        "bad", ["../x", "a/../../x", "/etc/passwd", "**/../..", "src/**/../../..", "..\\..\\x", "a\x00b", "x" * 5000, "\ud800"]
    )
    def test_normalize_path_still_refuses_escapes(self, ws, bad):
        with pytest.raises(ValueError):
            helpers.normalize_path(bad)

    @pytest.mark.parametrize("ok,expected", [(".", "."), ("./a//b/", "a/b"), ("a\\b", "a/b"), ("src/**", "src/**")])
    def test_normalize_path_keeps_its_contract(self, ws, ok, expected):
        assert helpers.normalize_path(ok) == expected

    def test_normalize_path_prefix_sibling_is_outside(self, ws):
        sibling = str(ws) + "-evil"
        with pytest.raises(ValueError):
            helpers.normalize_path(sibling + "/x")


# ============================================================== release


class TestRelease:
    def test_release_frees_exclusive_and_shared(self, ws, agent):
        reserve(["a.py"])
        reserve(["s.py"], mode="shared", region="function f")
        out = call(res.tool_release, {"paths": ["a.py", "s.py"]})
        assert sorted(out["released"]) == ["a.py", "s.py"]
        assert holders() == []

    def test_release_without_paths_frees_this_sessions_locks(self, ws, agent):
        reserve(["a.py", "b.py"])
        assert sorted(call(res.tool_release)["released"]) == ["a.py", "b.py"]

    def test_release_never_touches_another_agents_lock(self, ws, agent, monkeypatch):
        as_agent(monkeypatch, "agent-B")
        reserve(["a.py"])
        as_agent(monkeypatch, agent)
        assert call(res.tool_release, {"paths": ["a.py"]})["released"] == []
        assert holders() == [("agent-B", "a.py")]

    def test_release_of_a_forged_lock_with_our_name_only_removes_matching_path(self, ws, agent):
        forge(ws, "0123456789ab.json", lock_body(path="other.py", agent=agent))
        reserve(["a.py"])
        call(res.tool_release, {"paths": ["a.py"]})
        assert holders() == [(agent, "other.py")]

    def test_release_hostile_paths_do_not_raise(self, ws, agent):
        for bad in ("../x", "a\x00b", "", "x" * 5000):
            try:
                out = call(res.tool_release, {"paths": [bad]})
            except sf.SafetyError:
                continue
            assert out.get("released", []) == []


# ============================================================== conductor additions (L3 report)


class TestWorkspaceDataDirOutsideTheRepo:
    """Runtime databases must not live in the working tree: a repo can ship `.mail/mail.db`."""

    def test_ws_data_dir_is_private_keyed_by_the_real_workspace_and_outside_it(self, ws):
        d = st.ws_data_dir()
        import hashlib

        key = hashlib.sha256(os.path.realpath(ws).encode()).hexdigest()[:32]
        assert d == os.path.join(st.BEADS_VILLAGE_BASE, ".workspaces", key)
        assert not d.startswith(str(ws) + os.sep)
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
        assert st.ws_data_dir() == d  # stable

    def test_two_workspaces_get_two_dirs_and_a_symlinked_ws_gets_the_same_one(self, ws, monkeypatch):
        (ws / "a").mkdir()
        (ws / "b").mkdir()
        os.symlink(ws / "a", ws / "alias")
        monkeypatch.setattr(st, "WS", str(ws / "a"))
        da = st.ws_data_dir()
        monkeypatch.setattr(st, "WS", str(ws / "alias"))
        assert st.ws_data_dir() == da
        monkeypatch.setattr(st, "WS", str(ws / "b"))
        assert st.ws_data_dir() != da

    def test_mail_db_is_in_the_data_dir_and_a_repo_database_is_ignored(self, ws, agent):
        (ws / ".mail").mkdir()
        (ws / ".mail" / "mail.db").write_bytes(b"not a database, shipped by a hostile repo")
        assert st.mail_db_path() == os.path.join(st.ws_data_dir(), "mail.db")
        from beads_village.messaging import send_message

        send_message(db_path=st.mail_db_path(), sender=agent, subject="s", body="b", to="all", thread_id="t")
        assert (ws / ".mail" / "mail.db").read_bytes().startswith(b"not a database")

    def test_the_dot_workspaces_dir_is_not_a_team(self, ws):
        st.ws_data_dir()
        assert ".workspaces" not in st.get_available_teams()
        with pytest.raises(sf.ArgError):
            sf.validate_team(".workspaces")

    def test_symlinked_workspaces_dir_is_refused(self, ws):
        victim = ws.parent / "victim5"
        victim.mkdir()
        os.makedirs(st.BEADS_VILLAGE_BASE)
        os.symlink(victim, os.path.join(st.BEADS_VILLAGE_BASE, ".workspaces"))
        with pytest.raises(sf.UnsafePath):
            st.ws_data_dir()
        assert list(victim.iterdir()) == []

    def test_base_dir_is_private_and_a_symlinked_base_is_refused(self, ws, monkeypatch):
        st.team_dir("alpha")
        assert stat.S_IMODE(os.stat(st.BEADS_VILLAGE_BASE).st_mode) == 0o700
        os.chmod(st.BEADS_VILLAGE_BASE, 0o755)
        st.team_dir("alpha")
        assert stat.S_IMODE(os.stat(st.BEADS_VILLAGE_BASE).st_mode) == 0o700
        real = ws.parent / "real-base"
        real.mkdir()
        link = ws.parent / "link-base"
        os.symlink(real, link)
        monkeypatch.setattr(st, "BEADS_VILLAGE_BASE", str(link))
        with pytest.raises(sf.UnsafePath):
            st.team_dir("alpha")
        assert list(real.iterdir()) == []


class TestRegisterAgent:
    def test_registry_file_is_written_atomically_and_privately(self, ws, agent):
        # Integration: the registry (L3) is the one writer; register_agent only calls it.
        assert lc.register_agent() is True
        d = os.path.join(st.agent_registry_dir(), "registry")
        f = os.path.join(d, f"{agent}.json")
        assert json.load(open(f))["agent_id"] == agent
        assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
        assert sorted(n for n in os.listdir(d) if n != f"{agent}.json") == [".lock"]  # no temp left
        # no second writer: nothing else in <team>/agents
        assert os.listdir(st.agent_registry_dir()) == ["registry"]

    def test_a_symlink_at_the_registry_file_is_replaced_not_followed(self, ws, agent, tmp_path):
        victim = ws.parent / "victim-registry.json"
        victim.write_text("keep")
        d = os.path.join(st.agent_registry_dir(), "registry")
        os.makedirs(d, mode=0o700)
        f = os.path.join(d, f"{agent}.json")
        os.symlink(victim, f)
        assert lc.register_agent() is True
        assert victim.read_text() == "keep"
        assert not os.path.islink(f) and json.load(open(f))["agent_id"] == agent

    def test_registry_dir_symlink_is_refused(self, ws, agent):
        victim = ws.parent / "victim6"
        victim.mkdir()
        os.makedirs(os.path.join(st.BEADS_VILLAGE_BASE, "test-team"))
        os.symlink(victim, os.path.join(st.BEADS_VILLAGE_BASE, "test-team", "agents"))
        assert lc.register_agent() is False  # never raises; refuses to follow the link
        assert list(victim.iterdir()) == []


class TestAgentIdFromTheEnvironment:
    """BEADS_AGENT is an ownership key. Decision: an invalid one stops the server at startup."""

    def _import(self, tmp_path, **env):
        e = {k: v for k, v in os.environ.items() if k != "BEADS_AGENT"}
        e.update(env, PYTHONPATH=REPO)
        return subprocess.run(
            [sys.executable, "-c", "import beads_village.state as s; print(s.AGENT)"],
            env=e, capture_output=True, text=True, cwd=str(tmp_path),
        )

    @pytest.mark.parametrize("good", ["claude@host", "agent-1", "a.b_c+d", "A" * 64, "7"])
    def test_valid_ids_are_used_as_is(self, tmp_path, good):
        out = self._import(tmp_path, BEADS_AGENT=good)
        assert out.returncode == 0 and out.stdout.strip() == good

    @pytest.mark.parametrize(
        "bad", ["my agent", "../x", "a/b", "-x", ".x", "a..b", "A" * 65, "é", "a\nb", "a:b", " "]
    )
    def test_invalid_ids_stop_the_server_with_a_clear_message(self, tmp_path, bad):
        out = self._import(tmp_path, BEADS_AGENT=bad)
        assert out.returncode != 0 and "BEADS_AGENT" in out.stderr
        assert "Traceback" not in out.stderr

    def test_unset_or_empty_falls_back_to_the_pid_id(self, tmp_path):
        for env in ({}, {"BEADS_AGENT": ""}):
            out = self._import(tmp_path, **env)
            assert re.fullmatch(r"agent-\d+", out.stdout.strip()), out.stderr

    def test_a_pid_fallback_id_is_itself_valid(self):
        sf.validate_agent(f"agent-{os.getpid()}")


# ============================================================== found by the adversarial review


class TestReviewFindings:
    def test_dir_lock_conflicts_with_a_glob_that_can_match_inside_it(self, ws, agent, monkeypatch):
        for held, want in [("src", "src/x*/z"), ("src/xy", "src/x*/z"), ("src", "src/?c/*.py"),
                           ("src", "src/**/x.py"), ("src", "src/*/x.py"), ("src", "src/[a]b/q.py")]:
            for f in (ws / ".reservations").glob("*.json") if (ws / ".reservations").exists() else []:
                f.unlink()
            as_agent(monkeypatch, "agent-A")
            reserve([held])
            as_agent(monkeypatch, "agent-B")
            out = reserve([want])
            assert out["granted"] == [] and out["conflicts"], (held, want)

    def test_dir_lock_overlaps_a_stored_wildcard_first_pattern(self):
        """`**/x.py` and `*/x.py` can no longer be reserved (round 8), but a lock file a repo ships
        may hold them: the overlap test still sees them."""
        assert all(res.paths_overlap("src", w) for w in ("**/x.py", "*/x.py", "s?c/*.py", "[s]rc/q.py"))

    def test_dir_lock_does_not_conflict_with_an_unrelated_glob(self, ws, agent, monkeypatch):
        as_agent(monkeypatch, "agent-A")
        reserve(["src"])
        as_agent(monkeypatch, "agent-B")
        assert reserve(["docs/*.md", "lib/**", "s?x/*.py"])["conflicts"] == []

    def test_dotdot_after_a_symlink_is_resolved_like_the_os(self, ws, agent, monkeypatch):
        (ws / "real" / "sub").mkdir(parents=True)
        os.symlink(ws / "real" / "sub", ws / "lnk")
        assert helpers.normalize_path("lnk/../f.py") == "real/f.py"
        reserve(["real/f.py"])
        as_agent(monkeypatch, "agent-B")
        assert reserve(["lnk/../f.py"])["conflicts"]

    @pytest.mark.parametrize("p", ["**/..", "src/**/../x", "*/../x", "a/[b]/../c"])
    def test_dotdot_after_a_glob_is_refused(self, ws, p):
        with pytest.raises(ValueError):
            helpers.normalize_path(p)

    def test_nfd_symlink_name_is_looked_up_as_given(self, ws, agent, monkeypatch):
        nfd = unicodedata.normalize("NFD", "caf\u00e9")
        (ws / "real").mkdir()
        os.symlink(ws / "real", ws / nfd)
        assert helpers.normalize_path(nfd + "/g.py") == "real/g.py"

    def test_workspace_path_with_glob_characters(self, tmp_path, monkeypatch):
        w = tmp_path / "w[1]*"
        w.mkdir()
        monkeypatch.setattr(st, "WS", str(w))
        assert helpers.normalize_path(str(w / "src" / "*.py")) == "src/*.py"
        assert helpers.normalize_path(str(w / "a.py")) == "a.py"

    @pytest.mark.parametrize("mtime", [-1e12, -1.0, 0.0, 1e15, 2**40])
    def test_odd_mtime_cannot_make_every_operation_raise(self, ws, agent, mtime):
        p = forge(ws, "0123456789ab.json", lock_body(path="x", agent="mallory"))
        try:
            os.utime(p, (mtime, mtime))
        except (OverflowError, OSError, ValueError):
            pytest.skip("this file system refuses that mtime")
        assert reserve(["foo"])["granted"] == ["foo"]
        assert isinstance(listing(), list)
        assert isinstance(res.cleanup_expired_reservations(), int)
        assert call(res.tool_release, {"paths": ["foo"]})["released"] == ["foo"]

    def test_done_survives_an_unusable_lock_file(self, ws, agent, life):
        reserve(["mine.py"])
        st.S.issue = "x-1"
        lockfile = ws / ".reservations" / ".lock"
        lockfile.unlink()
        os.mkfifo(lockfile)
        with patch.object(lc, "br", br_mock(assignee=agent)):
            out = json.loads(run(lc.tool_done({"id": "x-1"})))
        assert out["ok"] == 1 and st.S.issue is None and "release" in out["hint"]
        assert st.S.reserved_files == {"mine.py"}  # still ours to release later

    def test_cleanup_is_best_effort_on_an_unusable_lock_file(self, ws, agent):
        reserve(["a.py"])
        lockfile = ws / ".reservations" / ".lock"
        lockfile.unlink()
        os.mkfifo(lockfile)
        assert res.cleanup_expired_reservations() == 0

    def test_a_granted_lock_is_always_readable_back(self, ws, agent):
        """4-byte characters used to escape to 12 bytes each and push the file over the read cap."""
        emoji = "\U0001F600"
        out = reserve([emoji * 1000], reason=emoji * 500, region=emoji * 500)
        assert out["granted"] == [emoji * 1000]
        assert [r["path"] for r in listing()] == [emoji * 1000]

    def test_an_oversize_lock_is_refused_not_silently_granted(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "_MAX_LOCK_BYTES", 300)
        out = reserve(["a.py"], reason="r" * 400)
        assert out["granted"] == [] and out["errors"]
        assert holders() == []

    def test_cap_cannot_be_dodged_by_unreadable_locks(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCKS_PER_AGENT", 3)
        emoji = "\U0001F600"
        out = reserve([f"{emoji * 1000}{i}" for i in range(10)], reason=emoji * 500, region=emoji * 500)
        assert len(out["granted"]) == 3

    def test_many_long_patterns_do_not_make_other_agents_calls_slow(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCKS_PER_AGENT", 100)
        as_agent(monkeypatch, "agent-evil")
        evil = [f"src/**/{chr(97 + i % 26) * 900}{i}" for i in range(50)]
        out = reserve(evil)
        assert len(out["granted"]) == 50, out
        as_agent(monkeypatch, "agent-victim")
        t = time.monotonic()
        out = reserve([f"src/dir{i}/f{i}.py" for i in range(50)])
        assert time.monotonic() - t < 2.0
        assert len(out["conflicts"]) == 50  # `src/**/aaaa...` can match under every one of them

    def test_cleanup_and_release_see_past_the_scan_limit(self, ws, agent, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCK_FILES", 5)
        for i in range(12):
            forge(ws, f"{i:012x}.json", lock_body(path=f"p{i}", agent="mallory", ttl=-100))
        assert res.cleanup_expired_reservations() == 12
        assert reserve(["ok.py"])["granted"] == ["ok.py"]
