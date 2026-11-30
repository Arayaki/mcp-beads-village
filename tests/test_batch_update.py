import json
from unittest.mock import AsyncMock, patch

import pytest

from beads_village.tools import TOOLS
from beads_village.tools import batch as bt
from beads_village.tools import issues as iss
from beads_village.tools import lifecycle as lc


def _fake_tools(**fns):
    tools = dict(TOOLS)
    for name, fn in fns.items():
        tools[name] = {**TOOLS.get(name, {}), "fn": fn}
    return tools


@pytest.mark.asyncio
async def test_batch_runs_in_order_and_stops_on_error():
    order = []

    async def ok(args):
        order.append("a")
        return '{"ok":1}'

    async def bad(args):
        order.append("b")
        return '{"error":"boom"}'

    with patch.dict(TOOLS, _fake_tools(ls=ok, show=bad, status=ok), clear=True):
        r = json.loads(await bt.tool_batch({"ops": [{"tool": "ls"}, {"tool": "show", "args": {"id": "x-1"}}, {"tool": "status"}]}))
    assert order == ["a", "b"]
    assert r["ok"] == 0 and r["ran"] == 2 and r["stopped_at"] == 1


@pytest.mark.asyncio
async def test_batch_continue_and_clip():
    async def big(args):
        return json.dumps({"x": "y" * 500})

    async def bad(args):
        return '{"error":"boom"}'

    with patch.dict(TOOLS, _fake_tools(ls=big, show=bad), clear=True):
        r = json.loads(await bt.tool_batch(
            {"ops": ["show", {"tool": "ls"}], "stop_on_error": False, "max_chars": 50}))
    assert r["ran"] == 2 and r["failed"] == 1
    clip = r["results"][1]["result"]
    assert clip["chars"] > 50 and "chars cut" in clip["clipped"]


@pytest.mark.asyncio
async def test_batch_blocks_nesting_and_unknown():
    r = json.loads(await bt.tool_batch({"ops": [{"tool": "batch"}], "stop_on_error": False}))
    assert r["results"][0]["ok"] is False
    r = json.loads(await bt.tool_batch({"ops": []}))
    assert "error" in r


@pytest.mark.asyncio
async def test_update_builds_br_command_and_reports_left():
    calls = []

    async def fake(*a, **k):
        calls.append(a)
        if a[0] == "show":
            return [{"id": "x-1", "acceptance_criteria": "- [x] one\n- [ ] two"}]
        return [{"id": "x-1"}]

    with patch.object(iss, "br", side_effect=fake):
        r = json.loads(await iss.tool_update(
            {"id": "x-1", "plan": "P", "note": "N", "check": ["1"], "ac": ["new"]}))
    cmd = next(c for c in calls if c[0] == "update")  # `show` (owner check) comes first
    assert cmd[:2] == ("update", "x-1")
    for flag in ("--design", "--append-notes", "--check-acceptance", "--add-acceptance"):
        assert flag in cmd
    assert r["ac_left"] == ["two"]


@pytest.mark.asyncio
async def test_done_refuses_with_unchecked_ac_unless_forced():
    calls = []

    async def fake(*a, **k):
        calls.append(a[0])
        if a[0] == "show":
            return [{"id": "x-1", "updated_at": "2026-01-01T00:00:00Z", "acceptance_criteria": "- [ ] tests pass"}]
        return [{"id": "x-1"}]

    with patch.object(lc, "br", side_effect=fake), \
         patch.object(lc, "send_msg", new_callable=AsyncMock), \
         patch.object(lc, "get_registry"):
        r = json.loads(await lc.tool_done({"id": "x-1"}))
        assert r["ok"] == 0 and r["ac_left"] == ["tests pass"]
        assert "close" not in calls
        r = json.loads(await lc.tool_done({"id": "x-1", "force": True}))
        assert r["ok"] == 1


@pytest.mark.asyncio
async def test_add_passes_acceptance_checklist():
    seen = {}

    async def fake(*a, **k):
        seen["cmd"] = a
        return {"id": "x-1"}

    with patch.object(iss, "br", side_effect=fake):
        await iss.tool_add({"title": "T", "ac": ["a", "b"], "parent": None})
    cmd = seen["cmd"]
    assert cmd[cmd.index("--acceptance-criteria") + 1] == "- [ ] a\n- [ ] b"
