"""Cross-lane wiring (R4): places where two lanes' code had to be joined.

- one agent-registry writer (L3) used by init (L1), status heartbeat (L2) and the server loop
- one `br` argv builder (L2) used by the dashboard (L3): tested in test_sec_l3
- the context store (L5) lives in state.ws_data_dir() (L1): tested in test_sec_l5
"""

import json
import os
import stat

import pytest

from beads_village import agent_registry as reg
from beads_village import server, state as st
from beads_village.tools import lifecycle as lc, maintenance as mt


def _registry_dir():
    return os.path.join(st.agent_registry_dir(), "registry")


@pytest.mark.asyncio
async def test_init_status_and_heartbeat_share_one_registry_writer(br_ws, monkeypatch):
    out = json.loads(await lc.tool_init({"role": "be", "leader": True}))
    assert out["ok"] == 1
    # exactly one file for this agent, in the registry dir, and nothing else under <team>/agents
    assert os.listdir(st.agent_registry_dir()) == ["registry"]
    f = os.path.join(_registry_dir(), "agent-test.json")
    assert stat.S_IMODE(os.stat(f).st_mode) == 0o600
    first = json.load(open(f))["last_seen"]

    # status shows it, with capabilities derived from role and leader flag
    res = json.loads(await mt.tool_status({"include_agents": True}))
    me = [a for a in res["agents"] if a["agent"] == "agent-test"]
    assert me and me[0]["capabilities"] == ["general", "be", "leader"] and me[0]["ws"] == str(br_ws)
    assert res["team_agents"] == 1 and res["total_workspaces"] == 1

    # the server's per-call heartbeat goes through safe_heartbeat (rate limited by the registry)
    calls = []
    real = reg.safe_heartbeat
    monkeypatch.setattr(reg, "safe_heartbeat", lambda *a, **k: calls.append(1) or real(*a, **k))
    server._heartbeat()
    assert calls == [1]
    reg.get_registry(st.WS)._beat_at.clear()  # let the next heartbeat write
    server._heartbeat()
    assert json.load(open(f))["last_seen"] >= first


def test_heartbeat_and_register_never_raise_on_a_broken_registry(ws, agent):
    # a symlinked registry dir: refused, no exception, nothing written through the link
    victim = ws.parent / "victim"
    victim.mkdir()
    os.makedirs(os.path.join(st.BEADS_VILLAGE_BASE, "test-team"))
    os.symlink(victim, os.path.join(st.BEADS_VILLAGE_BASE, "test-team", "agents"))
    assert lc.register_agent() is False
    server._heartbeat()
    assert reg.safe_heartbeat() is False
    assert mt.get_active_agents() == []
    assert list(victim.iterdir()) == []


def test_registry_dirs_come_from_team_dir(ws, agent, monkeypatch):
    """`_dir(create=True)` goes through state.team_dir (validated, private base and team dir)."""
    seen = []
    real = st.team_dir
    monkeypatch.setattr(st, "team_dir", lambda t=None: seen.append(t) or real(t))
    assert lc.register_agent() is True
    assert seen == ["test-team"]
    assert stat.S_IMODE(os.stat(os.path.join(st.BEADS_VILLAGE_BASE, "test-team")).st_mode) == 0o700


@pytest.mark.asyncio
async def test_dashboard_shows_the_locks_the_server_writes(ws, agent, monkeypatch):
    """L1 writes `expires` as an ISO string, the dashboard (L3) used to read only numbers:
    every lock was skipped (before L3's hardening the panel showed an error)."""
    from textual.widgets import Static

    from beads_village.dashboard import app as dash
    from beads_village.tools.reservations import tool_reserve

    r = json.loads(await tool_reserve({"paths": ["src/a.py"], "ttl": 300}))
    assert r["granted"]
    (ws / ".reservations" / "old-style.json").write_text(
        json.dumps({"path": "src/b.py", "agent": "agent-b", "expires": __import__("time").time() + 200})
    )
    (ws / ".reservations" / "gone.json").write_text(
        json.dumps({"path": "src/c.py", "agent": "agent-c", "expires": "2001-01-01T00:00:00"})
    )
    app = dash.BeadsVillageDashboard(workspace=str(ws))
    monkeypatch.setattr(dash.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no br")))
    async with app.run_test(size=(200, 60)) as pilot:
        await pilot.pause()
        await app.load_locks()
        text = app.query_one("#locks-content", Static).render().plain
    assert "a.py" in text and "agent-test" in text and "b.py" in text  # ISO and epoch both
    assert "c.py" not in text  # expired


def test_docs_text_that_must_live_in_code():
    """DOCS-update 'Text the integrator must put in code': guides and the br install hint."""
    import re

    from beads_village import cli_backend, resources

    pin = re.search(r"ad4212f[0-9a-f]{33}", open(os.path.join(os.path.dirname(__file__), "..", "bin", "lib", "br-install.js")).read())
    assert pin and f"--rev {pin.group(0)} --locked" in cli_backend.INSTALL_HINT  # same pin as the installer
    coord = resources.read_resource("beads://workflow/coordination")[0]["text"]
    for needle in ("BEADS_AGENT", "reclaim()", "not an access boundary", "ttl 1-3600", "max 10 write ops", "ambiguous"):
        assert needle in coord, needle
    assert "-32602" in resources.read_resource("beads://workflow/overview")[0]["text"]
    assert "isolated" not in coord  # C-08: teams are namespaces


def test_config_examples_use_variables_the_server_reads():
    import glob

    cfg = os.path.join(os.path.dirname(__file__), "..", "config")
    for path in glob.glob(os.path.join(cfg, "*.json")):
        text = open(path).read()
        assert "BEADS_AGENT_NAME" not in text and "BEADS_WORKING_DIR" not in text, path
        json.loads(text)


@pytest.mark.asyncio
async def test_update_check_accepts_a_number_as_the_guides_show(br_ws):
    """The workflow guide says `update(note=..., check=[1])`. F0's schema only allowed strings,
    so the documented call failed; ints are valid again (L2's tool code already handled them)."""
    from beads_village.dispatch import call_tool

    await lc.tool_init({})
    added = json.loads(await __import__("beads_village.tools.issues", fromlist=["x"]).tool_add(
        {"title": "t", "ac": ["first", "second"]}))
    iid = added["id"]
    claimed = json.loads(await lc.tool_claim({}))
    assert claimed["id"] == iid
    out = await call_tool("update", {"id": iid, "check": [1]})
    assert out.ok, out.text
    assert json.loads(out.text)["ac_left"] == ["second"]
    bad = await call_tool("update", {"id": iid, "check": [True]})
    assert not bad.ok and bad.code == -32602
