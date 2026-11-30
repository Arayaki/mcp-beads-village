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
