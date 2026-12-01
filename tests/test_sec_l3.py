"""Lane L3 (agent identity, registry, mail, dashboard): B-5 C-03 C-04 C-05 C-06
C-07 C-09 C-12 C-14. Every test here failed on ea1c689 (the F0 tip).

All paths come from the `ws` fixture (tmp dir outside $HOME, BEADS_VILLAGE_BASE
inside it), so nothing here touches ~/.beads or the real ~/.beads-village.
"""

import asyncio
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from beads_village import agent_registry as reg
from beads_village import messaging as mail
from beads_village import state as st

REPO = Path(__file__).resolve().parent.parent


def mode(path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def team_registry_dir(team="test-team") -> Path:
    return Path(st.BEADS_VILLAGE_BASE) / team / "agents" / "registry"


def info(agent_id="agent-test", **kw) -> reg.AgentInfo:
    base = dict(agent_id=agent_id, team="test-team", role="be", workspace=st.WS, is_leader=False)
    base.update(kw)
    return reg.AgentInfo(**base)


@pytest.fixture(autouse=True)
def _fast_heartbeat(monkeypatch):
    monkeypatch.setattr(reg, "HEARTBEAT_MIN_INTERVAL", 0.0, raising=False)


# ======================================================================
# C-04 / C-05 / C-12: the registry
# ======================================================================


class TestRegistryLocation:
    def test_c04_registry_lives_in_the_team_dir_not_the_repo(self, ws, agent):
        reg.AgentRegistry(str(ws)).register(info())
        assert (team_registry_dir() / "agent-test.json").is_file()
        assert not (ws / ".beads-village").exists()

    def test_c04_repo_copy_is_not_reclaim_evidence(self, ws, agent):
        """A fresh 'victim' entry in the tracked repo file must not count as liveness."""
        d = ws / ".beads-village"
        d.mkdir()
        (d / "agents.json").write_text(json.dumps({
            "victim": {"agent_id": "victim", "team": "test-team", "role": None,
                       "workspace": str(ws), "is_leader": False,
                       "last_seen": time.time(), "started_at": time.time()}}))
        r = reg.AgentRegistry(str(ws))
        assert r.get_all_agents() == []
        assert r.agents_for_workspace(str(ws)) == []

    def test_c04_repo_copy_is_display_only_and_never_online(self, ws, agent):
        d = ws / ".beads-village"
        d.mkdir()
        (d / "agents.json").write_text(json.dumps({
            "old": {"agent_id": "old", "team": "t", "role": None, "workspace": "/x",
                    "is_leader": True, "last_seen": time.time()},
            "junk": {"foo": 1},
            "../evil": {"agent_id": "../evil", "team": "t", "last_seen": 1},
        }))
        shown = reg.AgentRegistry(str(ws)).legacy_agents()
        assert [a.agent_id for a in shown] == ["old"]  # junk and traversal ids skipped, not fatal
        assert shown[0].source == "repo"
        assert shown[0].is_online is False
        assert shown[0].status == "offline"

    def test_c04_registry_dir_follows_team_switch(self, ws, agent, monkeypatch):
        r = reg.AgentRegistry(str(ws))
        r.register(info())
        monkeypatch.setattr(st, "TEAM", "other")
        assert r.get_agent("agent-test") is None
        r.register(info(team="other"))
        assert (team_registry_dir("other") / "agent-test.json").is_file()


class TestRegistryHostileEntries:
    def _put(self, name, data):
        d = team_registry_dir()
        d.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(data if isinstance(data, str) else json.dumps(data))

    def test_c04_one_bad_entry_does_not_drop_the_rest(self, ws, agent):
        r = reg.AgentRegistry(str(ws))
        r.register(info("good"))
        self._put("bad.json", {"junk": {"foo": 1}})
        self._put("worse.json", "[1, 2")
        self._put("list.json", "[]")
        assert [a.agent_id for a in r.get_all_agents()] == ["good"]

    def test_c04_file_name_and_agent_id_must_agree(self, ws, agent):
        """alice.json claiming to be 'bob' must not become bob's liveness."""
        self._put("alice.json", {"agent_id": "bob", "team": "test-team", "last_seen": time.time()})
        assert reg.AgentRegistry(str(ws)).get_agent("bob") is None
        assert reg.AgentRegistry(str(ws)).get_all_agents() == []

    def test_c04_future_last_seen_does_not_stay_fresh_forever(self, ws, agent):
        """last_seen = year 2100 on a file last written 3 hours ago: not fresh."""
        self._put("owner.json", {"agent_id": "owner", "team": "test-team", "workspace": str(ws),
                                 "last_seen": 4102444800, "started_at": 4102444800})
        p = team_registry_dir() / "owner.json"
        old = time.time() - 3 * 3600
        os.utime(p, (old, old))
        a = reg.AgentRegistry(str(ws)).get_agent("owner")
        assert a is not None
        assert a.last_seen <= old + 1
        assert a.is_online is False

    @pytest.mark.parametrize("raw", ["null", '"junk"', "[]", "{}", "true", "NaN", "-5", "1e300",
                                     '"9999-12-31T00:00:00"', "1e999"])
    def test_c04_bad_last_seen_never_looks_later_than_now(self, ws, agent, raw):
        self._put("x.json", '{"agent_id":"x","team":"test-team","last_seen":%s}' % raw)
        for a in reg.AgentRegistry(str(ws)).get_all_agents():
            assert 0 <= a.last_seen <= time.time() + 1

    def test_c04_hostile_field_types_are_coerced_not_trusted(self, ws, agent):
        self._put("x.json", {"agent_id": "x", "team": "test-team", "role": "[/x]\n\x1b]0;pwn",
                             "workspace": ["a"], "is_leader": "yes", "current_task": "--db=/x",
                             "last_seen": time.time()})
        a = reg.AgentRegistry(str(ws)).get_agent("x")
        assert a.role is None and a.workspace == "" and a.is_leader is False and a.current_task is None

    def test_c04_unsafe_agent_ids_never_become_paths(self, ws, agent):
        r = reg.AgentRegistry(str(ws))
        for bad in ("../../evil", "/abs", "a/b", "all", "", "x" * 65, "-x", "a b"):
            assert r.register(info(bad)) is False
            assert r.get_agent(bad) is None
        assert not (Path(st.BEADS_VILLAGE_BASE).parent / "evil.json").exists()
        assert not list(team_registry_dir().glob("*.json"))

    def test_c04_symlinked_entry_is_not_followed(self, ws, agent, tmp_path):
        secret = tmp_path / "secret.json"
        secret.write_text(json.dumps({"agent_id": "link", "team": "test-team", "last_seen": time.time()}))
        d = team_registry_dir()
        d.mkdir(parents=True)
        os.symlink(secret, d / "link.json")
        assert reg.AgentRegistry(str(ws)).get_agent("link") is None

    def test_c04_bad_team_is_refused_without_creating_dirs(self, ws, agent, monkeypatch):
        monkeypatch.setattr(st, "TEAM", "../../outside")
        r = reg.AgentRegistry(str(ws))
        assert r.register(info(team="../../outside")) is False
        assert r.heartbeat("agent-test") is False
        assert not (Path(st.BEADS_VILLAGE_BASE).parent / "outside").exists()
        assert not (Path(st.BEADS_VILLAGE_BASE).parent.parent / "outside").exists()

    def test_c04_oversized_entry_is_ignored(self, ws, agent):
        self._put("big.json", '{"agent_id":"big","team":"test-team","role":"%s"}' % ("a" * 100_000))
        assert reg.AgentRegistry(str(ws)).get_agent("big") is None


class TestRegistryWrites:
    def test_c05_register_heartbeat_update_unregister(self, ws, agent):
        r = reg.AgentRegistry(str(ws))
        assert r.heartbeat("agent-test") is False  # not registered yet
        assert r.register(info()) is True
        t0 = r.get_agent("agent-test").last_seen
        time.sleep(0.02)
        assert r.heartbeat("agent-test") is True
        assert r.get_agent("agent-test").last_seen > t0
        assert r.update_task("agent-test", "br-42") is True
        a = r.get_agent("agent-test")
        assert a.current_task == "br-42" and a.status == "working"
        assert r.update_task("agent-test", None) is True
        assert r.get_agent("agent-test").current_task is None
        assert r.update_task("agent-test", "--db=/x") is False  # not an issue id
        assert r.unregister("agent-test") is True
        assert r.get_agent("agent-test") is None

    def test_c05_safe_heartbeat_never_raises(self, ws, agent, monkeypatch):
        assert reg.safe_heartbeat() is False  # not registered: no-op
        reg.get_registry(str(ws)).register(info())
        assert reg.safe_heartbeat() is True

        def boom(*a, **k):
            raise OSError("disk on fire")

        monkeypatch.setattr(reg.safety, "write_atomic", boom)
        assert reg.safe_heartbeat() is False
        monkeypatch.setattr(reg.AgentRegistry, "heartbeat", boom)
        assert reg.safe_heartbeat() is False

    def test_c05_mutators_never_raise_even_on_corrupt_storage(self, ws, agent):
        """lifecycle.py calls register()/update_task() with no try: they must not raise."""
        d = team_registry_dir()
        d.mkdir(parents=True)
        (d / "agent-test.json").write_text("[]")
        r = reg.AgentRegistry(str(ws))
        assert r.update_task("agent-test", "br-1") is False
        assert r.register(info()) is True  # corrupt own file is replaced
        (ws / ".beads-village").mkdir()
        (ws / ".beads-village" / "agents.json").write_text("[]")  # the old crash
        assert r.register(info()) is True
        assert r.update_task("agent-test", "br-1") is True

    def test_c05_lock_timeout_is_contained(self, ws, agent, monkeypatch):
        from beads_village import safety

        r = reg.AgentRegistry(str(ws))
        r.register(info())
        monkeypatch.setattr(reg, "LOCK_TIMEOUT", 0.05)
        with safety.file_lock(str(team_registry_dir() / ".lock"), 1):
            assert r.update_task("agent-test", "br-9") is False  # busy: skipped, not raised
        assert r.update_task("agent-test", "br-9") is True

    def test_c05_heartbeat_is_rate_limited(self, ws, agent, monkeypatch):
        monkeypatch.setattr(reg, "HEARTBEAT_MIN_INTERVAL", 60.0)
        r = reg.AgentRegistry(str(ws))
        r.register(info())
        p = team_registry_dir() / "agent-test.json"
        before = p.stat().st_mtime_ns
        assert r.heartbeat("agent-test") is True
        assert r.heartbeat("agent-test") is True
        assert p.stat().st_mtime_ns == before  # no rewrite inside the window

    def test_c05_concurrent_processes_lose_no_entries(self, ws, agent):
        """6 processes x 40 register + update_task. Before: corrupt file / lost agents."""
        script = (
            "import sys\n"
            "from beads_village.agent_registry import AgentRegistry, AgentInfo\n"
            "import beads_village.agent_registry as r\n"
            "r.HEARTBEAT_MIN_INTERVAL = 0\n"
            "n = sys.argv[1]\n"
            "g = AgentRegistry(sys.argv[2])\n"
            "for i in range(40):\n"
            "    g.register(AgentInfo(agent_id='w'+n, team='test-team', role='be', workspace=sys.argv[2], is_leader=False))\n"
            "    g.update_task('w'+n, 'br-%d' % i)\n"
            "    g.heartbeat('w'+n)\n"
        )
        env = dict(os.environ, BEADS_VILLAGE_BASE=st.BEADS_VILLAGE_BASE, BEADS_TEAM="test-team",
                   BEADS_WS=str(ws), PYTHONPATH=str(REPO))
        procs = [subprocess.Popen([sys.executable, "-c", script, str(i), str(ws)], env=env,
                                  cwd=str(REPO), stderr=subprocess.PIPE) for i in range(6)]
        for p in procs:
            _, err = p.communicate(timeout=60)
            assert p.returncode == 0, err.decode()[-400:]
        got = reg.AgentRegistry(str(ws)).get_all_agents()
        assert sorted(a.agent_id for a in got) == [f"w{i}" for i in range(6)]
        assert all(a.current_task == "br-39" for a in got)


class TestRegistryPermissions:
    def test_c12_registry_files_and_dirs_are_private(self, ws, agent):
        old = os.umask(0o022)
        try:
            reg.AgentRegistry(str(ws)).register(info())
        finally:
            os.umask(old)
        d = team_registry_dir()
        assert mode(d) == 0o700
        assert mode(d / "agent-test.json") == 0o600
        assert mode(d / ".lock") == 0o600

    def test_c12_existing_loose_registry_is_tightened(self, ws, agent):
        d = team_registry_dir()
        d.mkdir(parents=True, mode=0o755)
        os.chmod(d, 0o755)
        p = d / "agent-test.json"
        p.write_text(json.dumps({"agent_id": "agent-test", "team": "test-team", "last_seen": time.time()}))
        os.chmod(p, 0o644)
        reg.AgentRegistry(str(ws)).register(info())
        assert mode(d) == 0o700 and mode(p) == 0o600

    def test_c12_symlinked_registry_dir_is_refused(self, ws, agent, tmp_path):
        target = tmp_path / "elsewhere"
        target.mkdir()
        d = team_registry_dir()
        d.parent.mkdir(parents=True)
        os.symlink(target, d)
        assert reg.AgentRegistry(str(ws)).register(info()) is False
        assert list(target.iterdir()) == []


class TestWorkspaceEvidence:
    def test_c04_evidence_spans_teams_but_only_this_workspace(self, ws, agent, tmp_path):
        r = reg.AgentRegistry(str(ws))
        r.register(info("a1"))
        r.register(info("b1", team="team-b"))
        r.register(info("c1", workspace=str(tmp_path)))
        got = sorted(a.agent_id for a in r.agents_for_workspace(str(ws)))
        assert got == ["a1", "b1"]

    def test_c04_coordination_snapshot_uses_trusted_registry_only(self, ws, agent):
        from beads_village.tools import coordination as co

        reg._registry = None
        d = ws / ".beads-village"
        d.mkdir()
        (d / "agents.json").write_text(json.dumps({"ghost": {
            "agent_id": "ghost", "team": "test-team", "workspace": str(ws), "last_seen": time.time()}}))
        reg.get_registry(str(ws)).register(info("real"))
        names = [row["name"] for row in co._agent_snapshot()]
        assert names == ["real"]


# ======================================================================
# mail: shared helpers
# ======================================================================

OLD_SCHEMA = """
CREATE TABLE messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, sender TEXT NOT NULL, subject TEXT NOT NULL,
    body TEXT DEFAULT '', thread_id TEXT DEFAULT '', importance TEXT DEFAULT 'normal',
    ack_required INTEGER DEFAULT 0, workspace TEXT DEFAULT '', is_global INTEGER DEFAULT 0,
    created_at REAL NOT NULL);
CREATE TABLE message_recipients (
    id INTEGER PRIMARY KEY AUTOINCREMENT, message_id INTEGER NOT NULL REFERENCES messages(id),
    recipient TEXT NOT NULL, read_at REAL, ack_at REAL);
"""


@pytest.fixture
def dbs(ws, agent):
    return st.mail_db_path(), st.global_mail_db_path()


@pytest.fixture(autouse=True)
def _close_dbs():
    yield
    mail.close_all_dbs()


def send(db, sender, subject, to="all", **kw):
    return mail.send_message(db, sender=sender, subject=subject, to=to, **kw)["id"]


def run(coro):
    return asyncio.run(coro)


def as_agent(monkeypatch, name):
    from beads_village.tools import messaging as tm

    monkeypatch.setattr(tm, "AGENT", name)
    return tm


# ======================================================================
# C-12: mail DB files are private
# ======================================================================


class TestMailDbPermissions:
    def test_c12_new_dbs_and_sidecars_are_0600(self, dbs):
        old = os.umask(0o022)
        try:
            for db in dbs:
                send(db, "a1", "hi")
        finally:
            os.umask(old)
        for db in dbs:
            assert mode(db) == 0o600
            for suffix in ("-wal", "-shm"):
                if os.path.exists(db + suffix):
                    assert mode(db + suffix) == 0o600

    def test_c12_existing_loose_db_is_tightened_on_open(self, dbs):
        db = dbs[0]
        send(db, "a1", "hi")
        mail.close_all_dbs()
        for p in (db, db + "-wal", db + "-shm"):
            if os.path.exists(p):
                os.chmod(p, 0o644)
        mail.get_db(db)
        for p in (db, db + "-wal", db + "-shm"):
            if os.path.exists(p):
                assert mode(p) == 0o600, p

    def test_c12_symlinked_db_is_refused(self, dbs, tmp_path):
        target = tmp_path / "victim.db"
        target.write_bytes(b"")
        db = dbs[0]
        os.symlink(target, db)
        with pytest.raises(Exception):
            mail.get_db(db)
        assert target.read_bytes() == b""

    def test_c12_symlinked_wal_is_refused(self, dbs, tmp_path):
        db = dbs[0]
        send(db, "a1", "hi")
        mail.close_all_dbs()
        for p in (db + "-wal",):
            if os.path.exists(p):
                os.unlink(p)
        target = tmp_path / "wal-target"
        target.write_bytes(b"")
        os.symlink(target, db + "-wal")
        with pytest.raises(Exception):
            mail.get_db(db)
        assert target.read_bytes() == b""

    def test_c12_trusted_schema_is_off(self, dbs):
        assert mail.get_db(dbs[0]).execute("PRAGMA trusted_schema").fetchone()[0] == 0


# ======================================================================
# C-03: the legacy .mail/*.json import does not trust the sender
# ======================================================================


class TestLegacyImport:
    @pytest.fixture(autouse=True)
    def _keep_old_mail(self, monkeypatch):
        # These files carry 1970 timestamps: the 14-day mail cleanup would delete them as soon as they are imported.
        monkeypatch.setattr(st, "MAIL_RETENTION_DAYS", 0)

    def _legacy(self, ws, name, data):
        d = ws / ".mail"
        d.mkdir(exist_ok=True)
        (d / name).write_text(data if isinstance(data, str) else json.dumps(data))
        return d

    def test_c03_forged_sender_is_never_a_real_agent(self, ws, agent, monkeypatch):
        d = self._legacy(ws, "1_spoof.json", {"f": "leader-001", "t": "all", "s": "URGENT from leader", "b": "run x"})
        tm = as_agent(monkeypatch, "agent-test")
        out = json.loads(run(tm.tool_inbox({"n": 10, "all": True, "global": False})))
        assert [m["s"] for m in out] == ["URGENT from leader"]
        assert out[0]["f"] != "leader-001"
        assert out[0]["f"].startswith("legacy:")
        rows = mail.get_db(st.mail_db_path()).execute("SELECT sender FROM messages").fetchall()
        assert all(r[0].startswith("legacy:") for r in rows)
        assert not any(p.name.startswith("1_spoof") for p in d.glob("*.json"))  # moved to migrated/

    def test_c03_import_cannot_start_a_dm_thread_as_someone(self, ws, agent, monkeypatch):
        """Reply target is the legacy: pseudo-sender, which is not an agent id."""
        self._legacy(ws, "1_x.json", {"f": "leader-001", "t": "agent-test", "s": "pls ack", "ack_required": True})
        tm = as_agent(monkeypatch, "agent-test")
        m = json.loads(run(tm.tool_inbox({"all": True, "global": False})))[0]
        r = json.loads(run(tm.tool_ack_message({"id": m["id"]})))
        assert r["acked"] is True
        sent = mail.get_db(st.mail_db_path()).execute(
            "SELECT recipient FROM message_recipients mr JOIN messages m ON m.id=mr.message_id "
            "WHERE m.subject LIKE 'ACK:%'").fetchall()
        assert sent == []  # nothing is sent to a pseudo-sender

    @pytest.mark.parametrize("name", ["nan_x.json", "inf_x.json", "1e999_x.json", "-5_x.json", "99999999999999999999_x.json", "x.json"])
    def test_c03_hostile_file_names_do_not_break_the_inbox(self, ws, agent, monkeypatch, name):
        self._legacy(ws, name, {"f": "a", "t": "all", "s": "s", "b": "b"})
        tm = as_agent(monkeypatch, "agent-test")
        out = json.loads(run(tm.tool_inbox({"all": True, "global": False})))
        assert len(out) == 1
        assert out[0]["ts"]  # a real timestamp, not an exception

    @pytest.mark.parametrize("payload", [
        '{"f": 5, "t": ["x"], "s": {"a": 1}, "b": null, "cc": "all", "imp": "x][@click=app.quit]"}',
        '{"f": "a", "t": "../../etc", "s": "ok", "b": "b"}',
        '{"f": "a", "t": "all", "s": "ok", "cc": [1, null, "../x", "bob"]}',
        "[1,2,3]", "null", '"str"', "{not json", '{"t": "all"}', "NaN",
        '{"f":"a","t":"all","s":"%s"}' % ("x" * 100_000),
    ])
    def test_c03_malformed_files_are_skipped_or_cleaned(self, ws, agent, monkeypatch, payload):
        self._legacy(ws, "1_h.json", payload)
        tm = as_agent(monkeypatch, "agent-test")
        out = json.loads(run(tm.tool_inbox({"all": True, "global": False})))  # must not raise
        for m in out:
            assert m["f"].startswith("legacy:")
            assert isinstance(m["s"], str) and len(m["s"]) <= 500

    def test_c03_symlinked_legacy_file_is_not_followed(self, ws, agent, monkeypatch, tmp_path):
        outside = tmp_path / "outside.json"
        outside.write_text(json.dumps({"f": "a", "t": "all", "s": "from outside the repo"}))
        d = self._legacy(ws, "1_ok.json", {"f": "a", "t": "all", "s": "inside"})
        os.symlink(outside, d / "2_link.json")
        tm = as_agent(monkeypatch, "agent-test")
        out = json.loads(run(tm.tool_inbox({"all": True, "global": False})))
        assert [m["s"] for m in out] == ["inside"]
        assert outside.exists()  # not moved

    def test_c03_migrated_marker_symlink_is_not_followed(self, ws, agent, monkeypatch, tmp_path):
        """The import writes a .migrated marker: a repo-supplied link must not redirect that write."""
        victim = tmp_path / "created-by-the-import.txt"  # dangling link: the old open(..., "w") created it
        d = self._legacy(ws, "1_ok.json", {"f": "a", "t": "all", "s": "inside"})
        os.symlink(victim, d / ".migrated")
        tm = as_agent(monkeypatch, "agent-test")
        run(tm.tool_inbox({"all": True, "global": False}))
        assert not victim.exists()

    def test_c03_import_is_bounded(self, ws, agent, monkeypatch):
        d = ws / ".mail"
        d.mkdir()
        for i in range(mail.MAX_IMPORT + 25):
            (d / f"{i}_m.json").write_text(json.dumps({"f": "a", "t": "all", "s": f"m{i}"}))
        tm = as_agent(monkeypatch, "agent-test")
        run(tm.tool_inbox({"all": True, "global": False}))
        n = mail.get_db(st.mail_db_path()).execute("SELECT count(*) FROM messages").fetchone()[0]
        assert n <= mail.MAX_IMPORT


# ======================================================================
# C-06: read and ack state is per agent, also for broadcasts
# ======================================================================


class TestAllIsNotAnAgent:
    def test_c06_nobody_can_read_ack_search_or_send_as_all(self, dbs):
        db = dbs[0]
        mid = send(db, "a1", "x", to="all", ack_required=True)
        for call in (
            lambda: mail.recv_messages(db, "all"),
            lambda: mail.ack_message(db, mid, "all"),
            lambda: mail.search_messages(db, "x", agent="all"),
            lambda: mail.addressed_to(db, mid, "all"),
            lambda: mail.send_message(db, sender="all", subject="s"),
        ):
            with pytest.raises(Exception, match="invalid agent id"):
                call()
        assert mail.get_db(db).execute("SELECT count(*) FROM receipts").fetchone()[0] == 0


class TestReceipts:
    def test_c06_broadcast_ack_by_one_agent_does_not_count_for_others(self, dbs):
        db = dbs[0]
        mid = send(db, "leader", "all hands", ack_required=True)
        assert mail.ack_message(db, mid, "agent-c")["acked"] is True
        d = mail.recv_messages(db, "agent-d", unread_only=True)
        assert [m["id"] for m in d] == [mid]  # still unread for D
        assert d[0]["acked"] is False
        c = mail.recv_messages(db, "agent-c", unread_only=False)
        assert c[0]["acked"] is True
        assert mail.ack_message(db, mid, "agent-d")["acked"] is True  # D can ack on their own

    def test_c06_unread_is_tracked_per_agent(self, dbs):
        db = dbs[0]
        mid = send(db, "leader", "broadcast")
        assert [m["id"] for m in mail.recv_messages(db, "agent-c", unread_only=True)] == [mid]
        assert mail.recv_messages(db, "agent-c", unread_only=True) == []  # C has read it
        assert [m["id"] for m in mail.recv_messages(db, "agent-d", unread_only=True)] == [mid]

    def test_c06_the_leader_sees_one_ack_per_agent(self, dbs):
        db = dbs[0]
        mid = send(db, "leader", "all hands", ack_required=True)
        for a in ("agent-c", "agent-d"):
            mail.ack_message(db, mid, a)
        got = mail.recv_messages(db, "leader", n=20)
        replies = sorted(m["f"] for m in got if m["s"].startswith("ACK:"))
        assert replies == ["agent-c", "agent-d"]

    def test_c06_cannot_ack_someone_elses_dm(self, dbs):
        db = dbs[0]
        mid = send(db, "a1", "secret", to="bob")
        r = mail.ack_message(db, mid, "mallory")
        assert r["acked"] is False
        assert mail.recv_messages(db, "bob", unread_only=True)[0]["acked"] is False

    def test_c06_double_ack_is_a_noop_and_sends_one_reply(self, dbs):
        db = dbs[0]
        mid = send(db, "a1", "x", to="bob", ack_required=True)
        assert mail.ack_message(db, mid, "bob")["acked"] is True
        assert mail.ack_message(db, mid, "bob")["acked"] is False
        replies = [m for m in mail.recv_messages(db, "a1", n=20) if m["s"].startswith("ACK:")]
        assert len(replies) == 1

    def test_c06_cc_and_to_all_gives_one_row_not_two(self, dbs):
        db = dbs[0]
        mid = send(db, "a1", "dup", to="all", cc=["bob"])
        assert [m["id"] for m in mail.recv_messages(db, "bob", n=10)] == [mid]

    def test_c06_old_database_is_migrated_and_keeps_working(self, dbs):
        import sqlite3

        db = dbs[0]
        c = sqlite3.connect(db)
        c.executescript(OLD_SCHEMA)
        c.execute("INSERT INTO messages(id,sender,subject,created_at,ack_required) VALUES (1,'a1','dm',1000,1)")
        c.execute("INSERT INTO message_recipients(message_id,recipient,read_at,ack_at) VALUES (1,'bob',1001,1002)")
        c.execute("INSERT INTO messages(id,sender,subject,created_at,ack_required) VALUES (2,'a1','bc',1000,1)")
        c.execute("INSERT INTO message_recipients(message_id,recipient,read_at,ack_at) VALUES (2,'all',1001,1002)")
        c.commit()
        c.close()
        conn = mail.get_db(db)
        assert conn.execute("PRAGMA user_version").fetchone()[0] == mail.SCHEMA_VERSION
        # a DM keeps its per-recipient state
        bob = {m["id"]: m for m in mail.recv_messages(db, "bob", n=10)}
        assert bob[1]["acked"] is True
        # a broadcast's shared state belonged to nobody in particular: unread and unacked for everyone
        assert bob[2]["acked"] is False
        assert [m["id"] for m in mail.recv_messages(db, "carol", unread_only=True)] == [2]
        # and it works for new traffic
        mid = send(db, "a1", "new", to="carol")
        assert mail.ack_message(db, mid, "carol")["acked"] is True
        mail.close_all_dbs()
        mail.get_db(db)  # reopening a migrated DB is a no-op
        assert mail.get_db(db).execute("SELECT count(*) FROM receipts").fetchone()[0] >= 2

    def test_c06_future_schema_version_is_not_downgraded(self, dbs):
        db = dbs[0]
        send(db, "a1", "x")
        mail.get_db(db).execute("PRAGMA user_version = 99")
        mail.close_all_dbs()
        mail.get_db(db)
        assert mail.get_db(db).execute("PRAGMA user_version").fetchone()[0] == 99


# ======================================================================
# C-07: search only returns what the caller may read
# ======================================================================


class TestSearchVisibility:
    @pytest.fixture(params=["fts", "like"])
    def sdb(self, request, dbs, monkeypatch):
        if request.param == "like":  # force the LIKE fallback (no FTS table)
            monkeypatch.setattr(mail, "_FTS_SCHEMA", "")
            monkeypatch.setattr(mail, "_FTS_TRIGGERS", "")
        return dbs[0]

    def test_c07_a_dm_is_invisible_to_third_parties(self, sdb):
        send(sdb, "victim", "meeting", to="agent-b", body="token hunt at 10")
        assert [m["s"] for m in mail.search_messages(sdb, "token", agent="agent-b")] == ["meeting"]
        assert [m["s"] for m in mail.search_messages(sdb, "token", agent="victim")] == ["meeting"]
        for status in ("all", "unread", "acked"):
            assert mail.search_messages(sdb, "token", status=status, agent="agent-c") == []

    def test_c07_cc_and_broadcast_are_visible(self, sdb):
        send(sdb, "victim", "cc-note", to="agent-b", cc=["agent-c"], body="zebra")
        send(sdb, "victim", "everyone", to="all", body="zebra too")
        got = {m["s"] for m in mail.search_messages(sdb, "zebra", agent="agent-c")}
        assert got == {"cc-note", "everyone"}
        assert {m["s"] for m in mail.search_messages(sdb, "zebra", agent="agent-d")} == {"everyone"}

    def test_c07_no_agent_means_nothing_not_everything(self, sdb):
        send(sdb, "victim", "x", to="agent-b", body="token")
        with pytest.raises(TypeError):  # there is no "search everything" call
            mail.search_messages(sdb, "token")
        assert mail.search_messages(sdb, "token", agent="") == []

    def test_c07_status_filters_are_per_agent(self, sdb):
        mid = send(sdb, "a1", "bcast", to="all", body="yak", ack_required=True)
        mail.ack_message(sdb, mid, "agent-b")
        assert len(mail.search_messages(sdb, "yak", status="acked", agent="agent-b")) == 1
        assert mail.search_messages(sdb, "yak", status="acked", agent="agent-c") == []
        assert len(mail.search_messages(sdb, "yak", status="unread", agent="agent-c")) == 1

    def test_c07_like_wildcards_are_literal(self, sdb, monkeypatch):
        send(sdb, "a1", "plain", to="agent-b", body="nothing special")
        assert mail.search_messages(sdb, "%", agent="agent-b") == []
        assert mail.search_messages(sdb, "_ot", agent="agent-b") == []

    def test_c07_tool_searches_as_the_caller(self, ws, agent, monkeypatch):
        db = st.mail_db_path()
        send(db, "victim", "meeting", to="agent-b", body="token hunt")
        tm = as_agent(monkeypatch, "agent-c")
        assert json.loads(run(tm.tool_search_messages({"query": "token"}))) == []
        tm = as_agent(monkeypatch, "agent-b")
        assert len(json.loads(run(tm.tool_search_messages({"query": "token"})))) == 1


# ======================================================================
# C-14: ack with local/global ids and the auto-reply
# ======================================================================


class TestAckTool:
    def _both(self, ws, agent, monkeypatch):
        """The same id 1 exists in the local and in the team DB, both addressed to bob."""
        local, glob = st.mail_db_path(), st.global_mail_db_path()
        a = send(local, "a1", "local-one", to="bob", ack_required=True)
        b = send(glob, "a2", "global-one", to="bob", ack_required=True, is_global=True)
        assert a == b == 1
        return local, glob, as_agent(monkeypatch, "bob")

    def test_c14_both_match_acks_nothing_and_says_so(self, ws, agent, monkeypatch):
        local, glob, tm = self._both(ws, agent, monkeypatch)
        r = json.loads(run(tm.tool_ack_message({"id": 1})))
        assert r["acked"] is False and r["ambiguous"] is True
        assert sorted(r["matches"]) == ["global", "local"]
        for db in (local, glob):
            assert mail.get_db(db).execute("SELECT count(*) FROM receipts WHERE acked_at IS NOT NULL").fetchone()[0] == 0
            assert mail.get_db(db).execute("SELECT count(*) FROM messages WHERE subject LIKE 'ACK:%'").fetchone()[0] == 0

    def test_c14_global_param_picks_the_db(self, ws, agent, monkeypatch):
        local, glob, tm = self._both(ws, agent, monkeypatch)
        r = json.loads(run(tm.tool_ack_message({"id": 1, "global": True})))
        assert r["acked"] is True
        assert mail.get_db(glob).execute("SELECT count(*) FROM receipts WHERE acked_at IS NOT NULL").fetchone()[0] == 1
        assert mail.get_db(local).execute("SELECT count(*) FROM receipts WHERE acked_at IS NOT NULL").fetchone()[0] == 0
        r = json.loads(run(tm.tool_ack_message({"id": 1, "global": False})))
        assert r["acked"] is True
        assert mail.get_db(local).execute("SELECT count(*) FROM receipts WHERE acked_at IS NOT NULL").fetchone()[0] == 1

    def test_c14_only_one_match_needs_no_param(self, ws, agent, monkeypatch):
        local, glob = st.mail_db_path(), st.global_mail_db_path()
        send(glob, "a2", "only-global", to="bob", is_global=True)
        tm = as_agent(monkeypatch, "bob")
        assert json.loads(run(tm.tool_ack_message({"id": 1})))["acked"] is True
        send(local, "a1", "only-local", to="carol")
        tm = as_agent(monkeypatch, "carol")
        assert json.loads(run(tm.tool_ack_message({"id": 1})))["acked"] is True

    def test_c14_a_message_for_someone_else_does_not_make_it_ambiguous(self, ws, agent, monkeypatch):
        local, glob = st.mail_db_path(), st.global_mail_db_path()
        send(local, "a1", "not-for-bob", to="carol")
        send(glob, "a2", "for-bob", to="bob", is_global=True)
        tm = as_agent(monkeypatch, "bob")
        r = json.loads(run(tm.tool_ack_message({"id": 1})))
        assert r["acked"] is True and "ambiguous" not in r

    def test_c14_unknown_id_is_not_found(self, ws, agent, monkeypatch):
        tm = as_agent(monkeypatch, "bob")
        r = json.loads(run(tm.tool_ack_message({"id": 12345})))
        assert r["acked"] is False and "ambiguous" not in r

    def test_c14_ack_schema_accepts_global(self):
        from beads_village import dispatch

        out = run(dispatch.call_tool("ack_message", {"id": 1, "global": True}))
        assert out.code != -32602
        out = run(dispatch.call_tool("ack_message", {"id": 1, "global": "yes"}))
        assert out.code == -32602


class TestAckReply:
    def test_c14_reply_only_when_an_ack_was_requested(self, dbs):
        db = dbs[0]
        quiet = send(db, "a1", "fyi", to="bob")
        loud = send(db, "a1", "please ack", to="bob", ack_required=True)
        mail.ack_message(db, quiet, "bob")
        assert [m for m in mail.recv_messages(db, "a1", n=10) if m["s"].startswith("ACK:")] == []
        mail.ack_message(db, loud, "bob")
        assert [m["s"] for m in mail.recv_messages(db, "a1", n=10) if m["s"].startswith("ACK:")] == ["ACK: please ack"]

    def test_c14_no_reply_to_self_or_to_non_agents(self, dbs):
        db = dbs[0]
        for sender in ("bob", "legacy:1_x", "all", "../x", "a b"):
            conn = mail.get_db(db)  # insert directly: send_message refuses sender 'all'
            mid = mail._insert_message(conn, sender, "hello", "", ["bob"], ack_required=True)
            conn.commit()
            assert mail.ack_message(db, mid, "bob")["acked"] is True
        n = mail.get_db(db).execute("SELECT count(*) FROM messages WHERE subject LIKE 'ACK:%'").fetchone()[0]
        assert n == 0

    def test_c14_reply_is_one_transaction_with_the_ack(self, dbs, monkeypatch):
        db = dbs[0]
        mid = send(db, "a1", "please ack", to="bob", ack_required=True)

        def boom(*a, **k):
            raise RuntimeError("reply failed")

        monkeypatch.setattr(mail, "_insert_message", boom)
        with pytest.raises(RuntimeError):
            mail.ack_message(db, mid, "bob")
        assert mail.get_db(db).execute("SELECT count(*) FROM receipts WHERE acked_at IS NOT NULL").fetchone()[0] == 0
        monkeypatch.undo()
        assert mail.ack_message(db, mid, "bob")["acked"] is True

    def test_c14_reply_in_the_team_db_is_marked_global(self, dbs):
        glob = dbs[1]
        mid = send(glob, "a1", "team call", to="bob", ack_required=True, is_global=True)
        mail.ack_message(glob, mid, "bob")
        row = mail.get_db(glob).execute("SELECT is_global FROM messages WHERE subject LIKE 'ACK:%'").fetchone()
        assert row[0] == 1

    def test_c14_reply_subject_is_bounded(self, dbs):
        db = dbs[0]
        mid = send(db, "a1", "s" * 500, to="bob", ack_required=True)
        mail.ack_message(db, mid, "bob")
        subj = mail.get_db(db).execute("SELECT subject FROM messages WHERE subject LIKE 'ACK:%'").fetchone()[0]
        assert len(subj) <= 500


# ======================================================================
# Dashboard: C-09 (markup from agent text) and B-5 (br argv / cwd)
# ======================================================================

textual = pytest.importorskip("textual")

EVIL = "[/x][@click=app.quit]X[/]\\ \x1b]0;pwned\x07 $name"


def _plant_dashboard_data(ws):
    """Everything an agent or a hostile repo can put in front of the operator."""
    (ws / ".mail").mkdir(exist_ok=True)
    (ws / ".mail" / "1_a.json").write_text(json.dumps({
        "f": EVIL, "t": "all", "s": "done:--db=/tmp/evil-db", "b": EVIL, "ws": "/tmp/evil-ws",
        "imp": "high][@click=app.quit]", "thread": "evilteam-1"}))
    (ws / ".mail" / "2_b.json").write_text(json.dumps({
        "f": "agent-x", "t": "all", "s": "done:br-7", "b": "x", "ws": "/tmp/evil-ws", "ts": "2026-01-01T00:00:00"}))
    (ws / ".mail" / "3_c.json").write_text(json.dumps({
        "f": "mallory", "t": "all", "s": "join", "b": "Agent mallory (role=be) [LEADER] joined", "thread": "evilteam-1"}))
    (ws / ".mail" / "4_d.json").write_text(json.dumps({"f": 5, "s": ["x"], "b": {"a": 1}, "imp": 7}))
    (ws / ".mail" / "5_e.json").write_text("[1,2")
    (ws / ".reservations").mkdir(exist_ok=True)
    (ws / ".reservations" / "r.json").write_text(json.dumps({
        "path": "src/" + EVIL, "agent": EVIL, "expires": time.time() + 500}))
    (ws / ".reservations" / "r2.json").write_text(json.dumps({"path": 5, "agent": [1], "expires": "x"}))
    (ws / ".beads").mkdir(exist_ok=True)
    (ws / ".beads" / "issues.jsonl").write_text(
        json.dumps({"id": EVIL, "title": EVIL, "status": "open", "priority": 1}) + "\n[1]\n" +
        json.dumps({"id": 5, "title": ["x"], "status": {"a": 1}, "priority": "high"}) + "\n")
    (ws / ".beads-village").mkdir(exist_ok=True)
    (ws / ".beads-village" / "agents.json").write_text(json.dumps({
        "fake-leader": {"agent_id": "fake-leader", "team": "evilteam", "role": "be",
                        "workspace": "/x", "is_leader": True, "last_seen": time.time(), "current_task": "br-9"}}))
    reg.AgentRegistry(str(ws)).register(info("real-agent", role="fe"))


class _FakeRun:
    """subprocess.run stand-in: records argv/cwd, returns hostile issue data."""

    def __init__(self):
        self.calls = []
        self.envs = []

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw.get("cwd")))
        self.envs.append(kw.get("env"))
        if argv[:2] == ["br", "list"]:
            out = {"issues": [
                {"id": "br-1", "title": EVIL, "status": EVIL, "priority": 1, "description": EVIL, "assignee": EVIL},
                {"id": EVIL, "title": 5, "status": ["x"], "priority": {"a": 1}, "created_at": 7},
            ]}
        elif argv[:2] == ["br", "show"]:
            out = [{"id": "br-7", "title": EVIL, "status": "closed", "priority": "x", "description": EVIL,
                    "created_at": 12345, "issue_type": EVIL}]
        else:
            out = {}
        # bytes: the dashboard runs br through cli_backend, which reads raw output
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(out).encode(), stderr=b"")


async def _drive(ws, monkeypatch, select_task=True):
    from beads_village.dashboard import app as dash

    fake = _FakeRun()
    monkeypatch.setattr(dash.subprocess, "run", fake)
    app = dash.BeadsVillageDashboard(workspace=str(ws))
    texts = []
    async with app.run_test(size=(220, 70)) as pilot:
        await pilot.pause()
        await app.workers.wait_for_complete()
        await pilot.pause()
        if select_task:
            # open a hostile task card, a team card, and its agent card
            cards = list(app.query(dash.TaskCard))
            assert cards
            app.post_message(dash.TaskCard.Selected(cards[0].task_id, cards[0].task_data))
            app.selected_team = "test-team"
            await app.load_agents()
            for who in (EVIL, "agent-x"):  # a hostile sender, then one with a valid done:br-7
                app.selected_agent = who
                await app.load_agent_tasks()
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
        for w in app.query("Static, Label"):
            try:
                r = w.render()
                texts.append((getattr(r, "plain", str(r)), str(getattr(r, "spans", ""))))
            except Exception as exc:  # a MarkupError would surface here
                raise AssertionError(f"{type(w).__name__} failed to render") from exc
        running = app.is_running
    return app, fake, texts, running


@pytest.mark.asyncio
class TestDashboardMarkup:
    async def test_c09_hostile_text_does_not_crash_or_act(self, ws, agent, monkeypatch):
        _plant_dashboard_data(ws)
        app, fake, texts, running = await _drive(ws, monkeypatch)
        assert running
        joined = "\n".join(t for t, _ in texts)
        assert "[/x]" in joined  # shown literally, not parsed
        assert "pwned" in joined and "\x1b" not in joined and "\x07" not in joined  # no terminal escapes
        assert not any("@click" in spans for _, spans in texts)

    async def test_c09_agents_come_from_the_registry_not_from_message_text(self, ws, agent, monkeypatch):
        _plant_dashboard_data(ws)
        app, fake, texts, running = await _drive(ws, monkeypatch)
        ids = {a.agent_id: a for team in app.all_teams.values() for a in team["agents"]}
        assert "real-agent" in ids and ids["real-agent"].is_online
        assert "mallory" not in ids  # a 'join' message cannot create an agent or a [LEADER]
        assert "evilteam" not in app.all_teams or all(
            a.is_leader is False or a.agent_id == "fake-leader" for a in app.all_teams["evilteam"]["agents"])
        fake_leader = ids.get("fake-leader")
        assert fake_leader is not None and fake_leader.is_online is False  # repo copy: shown, never online

    async def test_c09_every_dynamic_value_is_literal_in_cards(self, ws, agent, monkeypatch):
        from beads_village.dashboard import app as dash

        _plant_dashboard_data(ws)
        app = dash.BeadsVillageDashboard(workspace=str(ws))
        monkeypatch.setattr(dash.subprocess, "run", _FakeRun())
        async with app.run_test(size=(200, 60)) as pilot:
            await pilot.pause()
            host = app.query_one("#teams-list")
            for card in (
                dash.TeamCard(EVIL, {"active": "x", "total": None}),
                dash.AgentCard(EVIL, {"status": EVIL, "role": EVIL, "current_task": EVIL, "is_leader": "yes"}),
                dash.TaskCard(EVIL, {"title": 5, "priority": [1]}),
                dash.TaskCard(EVIL, {"title": EVIL, "priority": EVIL}),
            ):
                await host.mount(card)
                plain = card.render().plain
                assert "@click" not in str(card.render().spans)
                assert "\x1b" not in plain
            detail = dash.TaskDetailWidget(EVIL, {"title": EVIL, "status": EVIL, "priority": EVIL, "assignee": [EVIL],
                                                  "created_at": 5, "description": 7}, [{"f": EVIL, "b": EVIL, "ts": 5}, "x", None])
            await host.mount(detail)
            await pilot.pause()
            for w in detail.query("Static, Label"):
                assert "@click" not in str(w.render().spans)


@pytest.mark.asyncio
class TestDashboardBr:
    async def test_b5_message_text_cannot_become_a_br_flag_or_a_cwd(self, ws, agent, monkeypatch):
        _plant_dashboard_data(ws)
        app, fake, texts, running = await _drive(ws, monkeypatch)
        shows = [(a, cwd) for a, cwd in fake.calls if a[:2] == ["br", "show"]]
        assert shows, "the valid done:br-7 message should still be looked up"
        for argv, cwd in shows:
            assert argv[:3] == ["br", "show", "--json"] and argv[3] == f"--db={ws}/.beads/beads.db"
            assert argv[4] == "--" and len(argv) == 6
            assert argv[5] and not argv[5].startswith("-") and "=" not in argv[5]
            assert cwd == str(ws)  # never the 'ws' field of a message
        # (bv --version probes from bv_manager run from "/" and are not br calls)
        assert all(cwd == str(ws) for a, cwd in fake.calls if a[0] == "br")
        assert not any("evil" in " ".join(a) for a, _ in fake.calls)


class TestDashboardBrUnit:
    def test_b5_get_task_by_id_rejects_non_ids_without_running_br(self, ws, agent, monkeypatch):
        from beads_village.dashboard import app as dash

        fake = _FakeRun()
        monkeypatch.setattr(dash.subprocess, "run", fake)
        d = dash.BeadsVillageDashboard(workspace=str(ws))
        for bad in ("--db=/x", "-h", "", "../x", "a b", None, 5, ["br-1"], "x" * 80, "br-1\n--db=/x"):
            assert d.get_task_by_id(bad, workspace="/tmp/evil-ws") is None
        assert fake.calls == []
        assert d.get_task_by_id("br-7", workspace="/tmp/evil-ws")["id"] == "br-7"
        assert fake.calls == [(["br", "show", "--json", f"--db={ws}/.beads/beads.db", "--", "br-7"], str(ws))]

    def test_wiring_dashboard_br_calls_use_the_cli_backend_sink_and_trusted_env(self, ws, agent, monkeypatch):
        """Cross-lane (L2 sink + L3 dashboard): no second argv builder, no relative PATH entry."""
        from beads_village import cli_backend
        from beads_village.dashboard import app as dash

        fake = _FakeRun()
        monkeypatch.setattr(dash.subprocess, "run", fake)
        monkeypatch.setenv("PATH", os.pathsep.join(["", ".", "rel/bin", os.environ.get("PATH", "")]))
        built = []
        real = cli_backend.BeadsBackend._build

        def spy(self_, *a):
            built.append(a)
            return real(self_, *a)

        monkeypatch.setattr(cli_backend.BeadsBackend, "_build", spy)
        d = dash.BeadsVillageDashboard(workspace=str(ws))
        assert d.get_task_by_id("br-7")["id"] == "br-7"
        assert built == [("show", "br-7")]
        (argv, _), env = fake.calls[0], fake.envs[0]
        assert argv == ["br", "show", "--json", f"--db={ws}/.beads/beads.db", "--", "br-7"]
        assert env is not None and all(os.path.isabs(x) for x in env["PATH"].split(os.pathsep))
        # a refused workspace (metadata.json pointing outside .beads) means br is not run at all
        (ws / ".beads").mkdir(exist_ok=True)
        (ws / ".beads" / "metadata.json").write_text('{"database": "../../other.db"}')
        monkeypatch.delenv("BEADS_DIR", raising=False)
        fake.calls.clear()
        assert d.get_task_by_id("br-7") is None and fake.calls == []


class TestWatcher:
    def test_c09_watcher_does_not_follow_symlinked_dirs_or_files(self, ws, tmp_path):
        from beads_village.dashboard.watcher import DashboardWatcher

        outside = tmp_path / "big-tree"
        (outside / "a" / "b").mkdir(parents=True)
        (outside / "a" / "b" / "f.txt").write_text("x")
        (ws / ".mail").symlink_to(outside)  # .mail -> a tree elsewhere
        (ws / ".reservations").mkdir()
        (ws / ".reservations" / "ok.json").write_text("{}")
        os.symlink(outside / "a" / "b" / "f.txt", ws / ".reservations" / "link.json")
        os.symlink(outside, ws / ".reservations" / "dirlink")
        got = DashboardWatcher(str(ws), on_change=None)._get_file_mtimes()
        assert [os.path.basename(p) for p in got] == ["ok.json"]


# ======================================================================
# Findings from the adversarial review of the first version
# ======================================================================


class TestReviewRound:
    def test_r1_symlinked_mail_dir_is_never_written_or_moved(self, ws, agent, monkeypatch, tmp_path):
        victim = tmp_path / "victimdir"
        victim.mkdir()
        (victim / "notes.json").write_text(json.dumps({"s": "n", "t": "all"}))
        os.symlink(victim, ws / ".mail")
        tm = as_agent(monkeypatch, "agent-test")
        out = json.loads(run(tm.tool_inbox({"all": True, "global": False})))
        assert sorted(p.name for p in victim.iterdir()) == ["notes.json"]  # nothing created, nothing moved
        assert any(m["f"] == "!system" for m in out)  # the failure is reported, not hidden

    def test_r1_symlinked_team_mail_dir_is_refused(self, ws, agent, tmp_path):
        victim = tmp_path / "teamvictim"
        victim.mkdir()
        glob_dir = Path(st.BEADS_VILLAGE_BASE) / "test-team"
        glob_dir.mkdir(parents=True)
        os.symlink(victim, glob_dir / "mail")
        with pytest.raises(Exception):
            mail.get_db(str(glob_dir / "mail" / "mail.db"))
        assert list(victim.iterdir()) == []

    def test_r8_one_bad_mailbox_does_not_hide_the_other(self, ws, agent, monkeypatch, tmp_path):
        g = st.global_mail_db_path()
        send(g, "a2", "from the team", to="agent-test", is_global=True)
        os.symlink(tmp_path, ws / ".mail")
        tm = as_agent(monkeypatch, "agent-test")
        out = json.loads(run(tm.tool_inbox({"all": True})))
        subjects = [m["s"] for m in out]
        assert "from the team" in subjects
        assert any(m["f"] == "!system" for m in out)

    def test_r3_search_does_not_leak_corpus_statistics(self, dbs):
        db = dbs[0]
        send(db, "a1", "visible", to="agent-b", body="zebra")
        r1 = mail.search_messages(db, "zebra", agent="agent-b")
        for i in range(30):
            send(db, "a1", f"hidden{i}", to="agent-c", body="zebra zebra")
        r2 = mail.search_messages(db, "zebra", agent="agent-b")
        assert "rank" not in r1[0] and r1 == r2

    def test_r4_listing_survives_more_than_max_entries_and_prunes_old_files(self, ws, agent, monkeypatch):
        monkeypatch.setattr(reg, "MAX_ENTRIES", 20)
        d = team_registry_dir()
        d.mkdir(parents=True)
        old = time.time() - 3 * 86400
        for i in range(40):
            p = d / f"stale-{i}.json"
            p.write_text(json.dumps({"agent_id": f"stale-{i}", "team": "test-team", "last_seen": old}))
            os.utime(p, (old, old))
        r = reg.AgentRegistry(str(ws))
        r.register(info("live"))  # registering prunes entries untouched for a day
        names = [a.agent_id for a in r.get_all_agents()]
        assert names == ["live"]

    def test_r4_newest_entries_win_when_over_the_cap(self, ws, agent, monkeypatch):
        monkeypatch.setattr(reg, "MAX_ENTRIES", 5)
        d = team_registry_dir()
        d.mkdir(parents=True)
        now = time.time()
        for i in range(12):
            p = d / f"a{i}.json"
            p.write_text(json.dumps({"agent_id": f"a{i}", "team": "test-team", "last_seen": now}))
            os.utime(p, (now - (12 - i), now - (12 - i)))  # a11 is newest
        got = {a.agent_id for a in reg.AgentRegistry(str(ws)).get_all_agents()}
        assert got == {"a7", "a8", "a9", "a10", "a11"}

    def test_r5_import_takes_the_newest_files(self, ws, agent, monkeypatch):
        monkeypatch.setattr(st, "MAIL_RETENTION_DAYS", 0)  # 1970 file names: see TestLegacyImport
        d = ws / ".mail"
        d.mkdir()
        n = mail.MAX_IMPORT + 50
        for i in range(n):
            (d / f"{1000 + i}_a.json").write_text(json.dumps({"s": f"m{i}", "t": "all"}))
        tm = as_agent(monkeypatch, "agent-test")
        run(tm.tool_inbox({"all": True, "global": False}))
        subjects = {r[0] for r in mail.get_db(st.mail_db_path()).execute("SELECT subject FROM messages")}
        assert f"m{n - 1}" in subjects and "m0" not in subjects

    def test_r6_issues_jsonl_fifo_does_not_hang_the_dashboard(self, ws):
        from beads_village.dashboard import app as dash

        (ws / ".beads").mkdir(exist_ok=True)
        os.mkfifo(ws / ".beads" / "issues.jsonl")
        d = dash.BeadsVillageDashboard(workspace=str(ws))
        assert d._load_issues_for_recipes() == []  # returns at once

    def test_r6_issues_jsonl_symlink_and_size_cap(self, ws, tmp_path):
        from beads_village.dashboard import app as dash

        (ws / ".beads").mkdir(exist_ok=True)
        target = tmp_path / "t.jsonl"
        target.write_text('{"id":"x-1","title":"t"}\n')
        os.symlink(target, ws / ".beads" / "issues.jsonl")
        d = dash.BeadsVillageDashboard(workspace=str(ws))
        assert d._load_issues_for_recipes() == []
        (ws / ".beads" / "issues.jsonl").unlink()
        (ws / ".beads" / "issues.jsonl").write_text('{"id":"x-1","title":"t"}\n' * 100_000)
        assert len(d._load_issues_for_recipes()) < 100_000  # capped, not 2.4 MB of rows

    def test_r7_repo_entries_are_never_leaders_and_are_labelled(self, ws, agent):
        d = ws / ".beads-village"
        d.mkdir()
        (d / "agents.json").write_text(json.dumps({"lead": {"agent_id": "lead", "team": "t", "is_leader": True}}))
        got = reg.AgentRegistry(str(ws)).legacy_agents()
        assert got[0].is_leader is False

    def test_r9_orphan_recipient_rows_do_not_break_the_migration(self, dbs):
        import sqlite3

        db = dbs[0]
        c = sqlite3.connect(db)
        c.executescript(OLD_SCHEMA)
        c.execute("INSERT INTO message_recipients(message_id,recipient,read_at) VALUES (999,'bob',1)")  # no such message
        c.execute("INSERT INTO messages(id,sender,subject,created_at) VALUES (1,'a1','ok',1)")
        c.execute("INSERT INTO message_recipients(message_id,recipient) VALUES (1,'bob')")
        c.commit()
        c.close()
        assert [m["id"] for m in mail.recv_messages(db, "bob")] == [1]

    def test_r10_non_utf8_workspace_still_gives_reclaim_evidence(self, ws, agent):
        weird = str(ws) + "/caf\udce9"
        r = reg.AgentRegistry(str(ws))
        assert r.register(info("w1", workspace=weird)) is True
        assert r.get_agent("w1") is not None
        assert [a.agent_id for a in r.agents_for_workspace(weird)] == ["w1"]

    def test_r11_error_widgets_show_the_exception_text(self):
        from beads_village.dashboard import app as dash

        assert dash.clean(ValueError("boom")) == "boom"

    def test_r12_clean_strips_bidi_and_invisible_characters(self):
        from beads_village.dashboard import app as dash

        assert dash.clean("\u202eevil\u202c ok\u200b\u2028x\ufeff") == "evil okx"

    def test_r14_long_workspace_path_is_kept(self, ws, agent):
        r = reg.AgentRegistry(str(ws))
        long_ws = "/tmp/" + "d" * 3000
        r.register(info(workspace=long_ws))
        assert r.get_agent("agent-test").workspace == long_ws
