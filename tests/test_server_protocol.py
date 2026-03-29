import json
import pytest
from beads_village.server import handle_request


@pytest.mark.asyncio
async def test_initialize():
    resp = await handle_request({"method": "initialize", "id": 1, "params": {}})
    assert resp["result"]["protocolVersion"] == "2024-11-05"
    assert "tools" in resp["result"]["capabilities"]


@pytest.mark.asyncio
async def test_tools_list_count():
    resp = await handle_request({"method": "tools/list", "id": 2, "params": {}})
    tools = resp["result"]["tools"]
    assert len(tools) >= 21
    names = [t["name"] for t in tools]
    assert "init" in names
    assert "claim" in names
    assert "msg" in names


@pytest.mark.asyncio
async def test_unknown_tool_returns_error():
    resp = await handle_request(
        {
            "method": "tools/call",
            "id": 3,
            "params": {"name": "nonexistent", "arguments": {}},
        }
    )
    assert "error" in resp
    assert resp["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_ping():
    resp = await handle_request({"method": "ping", "id": 4, "params": {}})
    assert resp["result"] == {}
