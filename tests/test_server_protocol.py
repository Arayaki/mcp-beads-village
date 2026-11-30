import json
import re
from pathlib import Path

import pytest

from beads_village import __version__
from beads_village.server import (
    LEGACY_VERSIONS,
    MODERN_VERSIONS,
    handle_request,
)
from beads_village.tools import TOOLS

MODERN = MODERN_VERSIONS[0]


def modern_meta(version=MODERN, caps=True):
    meta = {"io.modelcontextprotocol/protocolVersion": version}
    if caps:
        meta["io.modelcontextprotocol/clientCapabilities"] = {}
    return {"_meta": meta}


# ---- legacy (initialize handshake) ----


@pytest.mark.asyncio
async def test_initialize_echoes_supported_legacy_version():
    for v in LEGACY_VERSIONS:
        resp = await handle_request(
            {"method": "initialize", "id": 1, "params": {"protocolVersion": v}}
        )
        assert resp["result"]["protocolVersion"] == v
        assert "tools" in resp["result"]["capabilities"]


@pytest.mark.asyncio
async def test_initialize_unknown_version_offers_newest_legacy():
    resp = await handle_request(
        {"method": "initialize", "id": 1, "params": {"protocolVersion": "1999-01-01"}}
    )
    assert resp["result"]["protocolVersion"] == LEGACY_VERSIONS[0]


@pytest.mark.asyncio
async def test_server_info_matches_package_version():
    resp = await handle_request({"method": "initialize", "id": 1, "params": {}})
    assert resp["result"]["serverInfo"] == {
        "name": "beads-village",
        "version": __version__,
    }
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    m = re.search(r'^version = "([^"]+)"', pyproject.read_text(), re.M)
    assert m and m.group(1) == __version__


@pytest.mark.asyncio
async def test_instructions_tool_count_is_accurate():
    resp = await handle_request({"method": "initialize", "id": 1, "params": {}})
    from beads_village.server import _visible_tools

    assert f"({len(_visible_tools())} tools)" in resp["result"]["instructions"]


@pytest.mark.asyncio
async def test_notifications_get_no_response():
    assert await handle_request({"method": "notifications/initialized"}) is None
    assert await handle_request({"method": "notifications/whatever"}) is None


@pytest.mark.asyncio
async def test_tools_list_count():
    resp = await handle_request({"method": "tools/list", "id": 2, "params": {}})
    tools = resp["result"]["tools"]
    from beads_village.server import _visible_tools

    assert len(tools) == len(_visible_tools())
    names = [t["name"] for t in tools]
    assert "init" in names
    assert "claim" in names
    assert "msg" in names


@pytest.mark.asyncio
async def test_unknown_tool_returns_invalid_params():
    resp = await handle_request(
        {
            "method": "tools/call",
            "id": 3,
            "params": {"name": "nonexistent", "arguments": {}},
        }
    )
    assert resp["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_unknown_method():
    resp = await handle_request({"method": "nope", "id": 9, "params": {}})
    assert resp["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_ping():
    resp = await handle_request({"method": "ping", "id": 4, "params": {}})
    assert resp["result"] == {}


# ---- modern (per-request _meta, 2026-07-28) ----


@pytest.mark.asyncio
async def test_server_discover():
    resp = await handle_request(
        {"method": "server/discover", "id": "d1", "params": modern_meta()}
    )
    r = resp["result"]
    assert r["resultType"] == "complete"
    assert MODERN in r["supportedVersions"]
    assert "tools" in r["capabilities"]
    assert r["_meta"]["io.modelcontextprotocol/serverInfo"]["version"] == __version__
    assert r["instructions"]


@pytest.mark.asyncio
async def test_modern_unsupported_version():
    resp = await handle_request(
        {"method": "tools/list", "id": 5, "params": modern_meta("1900-01-01")}
    )
    err = resp["error"]
    assert err["code"] == -32022
    assert err["data"]["requested"] == "1900-01-01"
    assert MODERN in err["data"]["supported"]


@pytest.mark.asyncio
async def test_modern_missing_client_capabilities():
    resp = await handle_request(
        {"method": "tools/list", "id": 6, "params": modern_meta(caps=False)}
    )
    assert resp["error"]["code"] == -32602


@pytest.mark.asyncio
async def test_modern_tools_list_without_handshake():
    resp = await handle_request(
        {"method": "tools/list", "id": 7, "params": modern_meta()}
    )
    r = resp["result"]
    assert r["resultType"] == "complete"
    from beads_village.server import _visible_tools

    assert len(r["tools"]) == len(_visible_tools())
    assert "io.modelcontextprotocol/serverInfo" in r["_meta"]


@pytest.mark.asyncio
async def test_modern_rejects_initialize():
    resp = await handle_request(
        {"method": "initialize", "id": 8, "params": modern_meta()}
    )
    assert "error" in resp


@pytest.mark.asyncio
async def test_legacy_results_have_no_modern_fields():
    resp = await handle_request({"method": "tools/list", "id": 2, "params": {}})
    assert "resultType" not in resp["result"]
    assert "_meta" not in resp["result"]


# ---- structured output ----


def test_tool_result_dict_has_structured_content():
    from beads_village.server import _tool_result

    r = _tool_result('{"id":"x-1","t":"A"}')
    assert r["structuredContent"] == {"id": "x-1", "t": "A"}
    assert "isError" not in r


def test_tool_result_error_sets_is_error():
    from beads_village.server import _tool_result

    r = _tool_result('{"error":"boom","hint":"h"}')
    assert r["isError"] is True


def test_tool_result_list_is_wrapped():
    from beads_village.server import _tool_result

    assert _tool_result("[1,2]")["structuredContent"] == {"items": [1, 2]}


@pytest.mark.asyncio
async def test_tools_list_has_output_schemas():
    resp = await handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    by_name = {t["name"]: t for t in resp["result"]["tools"]}
    for name in ("claim", "done", "ls", "reserve", "reclaim"):
        assert by_name[name]["outputSchema"]["type"] == "object"
    assert "outputSchema" not in by_name["reservations"]


@pytest.mark.asyncio
async def test_resources_list_and_read():
    r = await handle_request({"jsonrpc": "2.0", "id": 1, "method": "resources/list"})
    uris = [x["uri"] for x in r["result"]["resources"]]
    assert "beads://workflow/overview" in uris
    r = await handle_request(
        {"jsonrpc": "2.0", "id": 2, "method": "resources/read",
         "params": {"uri": "beads://workflow/overview"}}
    )
    assert "claim()" in r["result"]["contents"][0]["text"]
    r = await handle_request(
        {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": "beads://nope"}}
    )
    assert r["error"]["code"] == -32002


@pytest.mark.asyncio
async def test_default_annotations_are_omitted():
    resp = await handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    for t in resp["result"]["tools"]:
        for k, v in (t.get("annotations") or {}).items():
            assert {"readOnlyHint": False, "destructiveHint": True,
                    "idempotentHint": False, "openWorldHint": True}.get(k) != v


@pytest.mark.asyncio
async def test_bv_tools_hidden_without_bv(monkeypatch):
    import shutil

    real = shutil.which
    monkeypatch.setattr(shutil, "which", lambda c: None if c == "bv" else real(c))
    resp = await handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    names = {t["name"] for t in resp["result"]["tools"]}
    assert "bv_insights" not in names and "claim" in names
