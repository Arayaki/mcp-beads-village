import json
from unittest.mock import AsyncMock, patch

import pytest

from beads_village import context_store as cs
from beads_village import state as st


@pytest.fixture(autouse=True)
def ws(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "WS", str(tmp_path))
    cs.close_all()
    yield tmp_path
    cs.close_all()


def _big_list(n=80):
    return json.dumps({"items": [
        {"id": f"x-{i}", "t": f"task {i}", "s": "open",
         "desc": ("database migration" if i == 42 else "frontend polish") + " " + "pad " * 20}
        for i in range(n)]})


def test_small_output_passes_through():
    assert cs.replace_large("ls", '{"items":[]}') is None


def test_large_output_replaced_with_intent_matches():
    text = _big_list()
    rep = cs.replace_large("ls", text, intent="database migration")
    assert rep["bytes"] == len(text.encode()) and rep["chunks"] == 80
    assert rep["matches"][0]["title"].startswith("x-42")
    assert len(json.dumps(rep)) < len(text) / 2


def test_find_searches_stored_output():
    rep = cs.replace_large("ls", _big_list())
    hits = cs.search("migration", ref=rep["stored"])
    assert hits and hits[0]["title"].startswith("x-42")
    assert cs.get_chunk(rep["stored"], 0)["title"].startswith("x-0")


def test_text_chunks_never_cut_lines():
    text = "\n".join(f"line {i} " + "y" * 50 for i in range(200))
    chunks = cs.chunk_output("log", text)
    assert all(len(b.encode()) <= cs.CHUNK_MAX for _, b in chunks)
    assert "\n".join(b for _, b in chunks) == text


def test_stats_and_errors_from_journal():
    cs.log_call("ls", 10000, 900, True)
    cs.log_call("show", 300, 300, False, "boom")
    s = cs.stats()
    assert s["calls"] == 2 and s["raw_bytes"] == 10300 and s["saved_pct"] > 80
    assert cs.recent_errors()[0]["error"] == "boom"


@pytest.mark.asyncio
async def test_server_gate_replaces_and_full_bypasses(monkeypatch):
    from beads_village import server
    from beads_village.tools import TOOLS

    async def big(args):
        return _big_list()

    monkeypatch.setitem(TOOLS, "ls", {**TOOLS["ls"], "fn": big})
    r = await server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "ls", "arguments": {"intent": "database migration"}}})
    sc = r["result"]["structuredContent"]
    assert "stored" in sc and sc["matches"][0]["title"].startswith("x-42")
    r = await server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "ls", "arguments": {"full": True}}})
    assert len(r["result"]["structuredContent"]["items"]) == 80


@pytest.mark.asyncio
async def test_batch_queries_return_only_answers(monkeypatch):
    from beads_village.tools import TOOLS
    from beads_village.tools.batch import tool_batch

    async def show(args):
        if args["id"] == "x-1":
            return json.dumps([{"id": "x-1", "title": "A", "notes": "blocked by schema change"}])
        return json.dumps([{"id": "x-2", "title": "B", "notes": "ready to ship"}])

    monkeypatch.setitem(TOOLS, "show", {**TOOLS["show"], "fn": show})
    r = json.loads(await tool_batch({"ops": [
        {"tool": "show", "args": {"id": "x-1"}}, {"tool": "show", "args": {"id": "x-2"}}],
        "queries": ["schema"]}))
    assert "results" not in r
    assert r["answers"]["schema"][0]["title"].startswith("x-1")


@pytest.mark.asyncio
async def test_resume_budget_and_pointers(monkeypatch):
    from beads_village.tools import context as ctx

    async def fake_br(*a, **k):
        if a[0] == "list":
            return [{"id": "x-1"}]
        return [{"id": "x-1", "title": "Build API", "status": "in_progress",
                 "acceptance_criteria": "- [x] a\n- [ ] tests pass",
                 "notes": "n1\nhalfway there", "design": "P" * 5000}]

    monkeypatch.setattr(ctx.S, "issue", None)
    with patch.object(ctx, "br", side_effect=fake_br), \
         patch("beads_village.tools.messaging.recv_msgs", new=AsyncMock(return_value=[])), \
         patch("beads_village.tools.reservations.get_active_reservations", return_value=[]):
        r = json.loads(await ctx.tool_resume({}))
    assert r["tasks"][0]["id"] == "x-1"
    assert r["ac_left"] == ["tests pass"] and r["last_note"] == "halfway there"
    assert "plan" not in r and any("plan" in m for m in r["more"])
    assert len(json.dumps(r)) <= 2200
