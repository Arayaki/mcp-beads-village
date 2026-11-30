"""Beads Village MCP - Multi-agent workflow with Beads + Agent Mail.

Combines:
- Beads (Steve Yegge): Git-native issue tracker for AI agents
- Agent Mail concepts: File reservations + messaging for coordination

Best practices from https://steve-yegge.medium.com/beads-best-practices-2db636b9760c

Protocol: dual-era MCP server.
- Modern (2026-07-28+): every request carries its version in
  params._meta["io.modelcontextprotocol/protocolVersion"]; no handshake;
  `server/discover` is mandatory.
- Legacy (2025-11-25 and earlier): `initialize` handshake, then plain requests.
"""

import asyncio
import json
import os
import sys
from typing import Any, Dict, Optional

from . import __version__
from .helpers import j
from .tools import TOOLS
from .resources import list_resources, read_resource

SERVER_NAME = "beads-village"

# Newest first. Modern versions use per-request _meta, legacy ones use initialize.
MODERN_VERSIONS = ["2026-07-28"]
LEGACY_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
SUPPORTED_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

ERR_INVALID_PARAMS = -32602
ERR_METHOD_NOT_FOUND = -32601
ERR_UNSUPPORTED_VERSION = -32022

SERVER_INFO = {"name": SERVER_NAME, "version": __version__}
CAPABILITIES: Dict[str, Any] = {"tools": {}, "resources": {}}


def _instructions() -> str:
    return f"""Beads Village MCP - Multi-agent task coordination ({len(_visible_tools())} tools).

WORKFLOW: init() → claim() → update(plan) → reserve() → work → done() → restart session

SAVE TURNS: batch(ops=[...], queries?) runs several tools in one call

SAVE CONTEXT: results over 4 KB are stored, not returned. Any tool takes intent="what you need" (best chunks) or full=true. find(query, ref) for more. resume() after compaction

GUIDE: read resource beads://workflow/overview

RULES: init first | reserve before edit (globs ok: src/auth/**) | add issues for >2min work

STALE: reclaim() lists stuck claims | reclaim(id) takes over an abandoned one

RESPONSE: id=ID, t=title, p=pri(0-4), s=status, f=from, b=body

TEAMS: init(team="x") to join | msg(global=true,to="all") for broadcast

CONSOLIDATED: broadcast→msg(global=true) | discover→status(include_agents=true) | ready→ls(status="ready")"""


def _error(req_id: Any, code: int, message: str, data: Optional[dict] = None) -> dict:
    err: Dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _negotiate_legacy(requested: Any) -> str:
    """Echo a supported legacy version, else offer our newest legacy one."""
    if requested in LEGACY_VERSIONS:
        return requested
    return LEGACY_VERSIONS[0]


# MCP spec defaults; hints equal to these are omitted to keep tools/list small.
_ANNOTATION_DEFAULTS = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}


def _visible_tools() -> list:
    """Tool names to advertise: hide tools whose optional binary is missing."""
    import shutil

    return [
        k for k, v in TOOLS.items() if not v.get("requires") or shutil.which(v["requires"])
    ]


def _tool_defs() -> list:
    tools = []
    for k in _visible_tools():
        v = TOOLS[k]
        schema = v["input"]
        if schema.get("required") == []:
            schema = {kk: vv for kk, vv in schema.items() if kk != "required"}
        tool_def = {"name": k, "description": v["desc"], "inputSchema": schema}
        hints = {
            a: val
            for a, val in (v.get("annotations") or {}).items()
            if _ANNOTATION_DEFAULTS.get(a) != val
        }
        if hints:
            tool_def["annotations"] = hints
        if "output" in v:
            tool_def["outputSchema"] = v["output"]
        tools.append(tool_def)
    return tools


# Tools that already budget their own output.
_UNGATED = {"find", "resume"}


def _gate(name: str, text: str, intent: str, full: bool) -> str:
    """Run, then replace: big results go to the FTS5 store, not the context.

    The agent gets the chunks that best match `intent` (or the first ones),
    a ref, and how to fetch more. Every call is journaled for stats/resume.
    """
    from . import context_store as cs

    out, stored = text, False
    try:
        if not full and name not in _UNGATED:
            rep = cs.replace_large(name, text, intent)
            if rep is not None:
                out, stored = j(rep), True
        err = ""
        try:
            data = json.loads(text)
            if isinstance(data, dict) and data.get("error") and data.get("ok") != 1:
                err = str(data["error"])
        except (json.JSONDecodeError, TypeError):
            pass
        cs.log_call(name, len(text.encode()), len(out.encode()), stored, err)
    except Exception:
        return text  # the store must never break a tool call
    return out


def _heartbeat() -> None:
    """Mark this agent alive after every tool call (liveness for reclaim).

    No-op until init() has registered the agent.
    """
    try:
        from . import state
        from .agent_registry import get_registry

        get_registry(state.WS).heartbeat(state.AGENT)
    except Exception:
        pass


def _tool_result(text: str) -> dict:
    """Text content plus structuredContent; isError when the tool reports one."""
    result: Dict[str, Any] = {"content": [{"type": "text", "text": text}]}
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return result
    if isinstance(data, dict):
        result["structuredContent"] = data
        if data.get("error") and data.get("ok") != 1:
            result["isError"] = True
    elif isinstance(data, list):
        result["structuredContent"] = {"items": data}
    return result


async def _call_tool(req_id: Any, params: dict) -> dict:
    name = params.get("name", "")
    args = params.get("arguments") or {}

    if name not in TOOLS:
        # Spec: unknown tool is an Invalid params protocol error.
        return _error(
            req_id,
            ERR_INVALID_PARAMS,
            f"Unknown tool: {name}. Available tools: {', '.join(TOOLS.keys())}",
        )

    try:
        # Output gate controls, read by the server, not by the tool.
        args = dict(args)
        intent = str(args.pop("intent", "") or "")
        full = bool(args.pop("full", False))
        if name == "batch" and not intent and args.get("queries"):
            intent = " ".join(map(str, args["queries"]))

        result = await TOOLS[name]["fn"](args)
        _heartbeat()
        return {"jsonrpc": "2.0", "id": req_id, "result": _tool_result(_gate(name, result, intent, full))}
    except Exception as e:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": j(
                            {
                                "error": str(e),
                                "hint": f"Tool '{name}' failed. Try 'doctor' to check workspace health.",
                            }
                        ),
                    }
                ],
                "isError": True,
            },
        }


async def _dispatch(method: str, params: dict, req_id: Any, modern: bool) -> dict:
    if method == "initialize":
        if modern:
            return _error(
                req_id,
                ERR_INVALID_PARAMS,
                "initialize is not used with modern protocol versions; call server/discover",
            )
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": _negotiate_legacy(params.get("protocolVersion")),
                "capabilities": CAPABILITIES,
                "serverInfo": SERVER_INFO,
                "instructions": _instructions(),
            },
        }

    if method == "server/discover":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "supportedVersions": MODERN_VERSIONS,
                "capabilities": CAPABILITIES,
                "instructions": _instructions(),
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": _tool_defs()}}

    if method == "tools/call":
        return await _call_tool(req_id, params)

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": list_resources()}}

    if method == "resources/read":
        contents = read_resource(params.get("uri", ""))
        if contents is None:
            return _error(req_id, -32002, f"Resource not found: {params.get('uri', '')}")
        return {"jsonrpc": "2.0", "id": req_id, "result": {"contents": contents}}

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    return _error(req_id, ERR_METHOD_NOT_FOUND, f"Unknown method: {method}")


async def handle_request(req: dict) -> Optional[dict]:
    """Handle one JSON-RPC message. Returns None for notifications."""
    if not isinstance(req, dict):
        return _error(None, -32600, "Invalid Request")

    method = req.get("method", "")
    params = req.get("params") or {}
    req_id = req.get("id")

    # Notifications (no id) never get a response.
    if "id" not in req:
        return None

    if not isinstance(params, dict):
        return _error(req_id, ERR_INVALID_PARAMS, "params must be an object")

    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    version = meta.get(META_VERSION)
    modern = version is not None

    if modern:
        if version not in MODERN_VERSIONS:
            return _error(
                req_id,
                ERR_UNSUPPORTED_VERSION,
                "Unsupported protocol version",
                {"supported": SUPPORTED_VERSIONS, "requested": version},
            )
        if META_CLIENT_CAPS not in meta:
            return _error(
                req_id,
                ERR_INVALID_PARAMS,
                f"Missing required _meta field: {META_CLIENT_CAPS}",
            )

    resp = await _dispatch(method, params, req_id, modern)

    if modern and "result" in resp:
        result = resp["result"]
        result.setdefault("resultType", "complete")
        result.setdefault("_meta", {})[META_SERVER_INFO] = SERVER_INFO

    return resp


def run_server():
    """Run MCP server on stdio."""
    import warnings

    warnings.filterwarnings("ignore")

    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        while True:
            line = sys.stdin.buffer.readline()
            if not line:
                break

            try:
                req = json.loads(line.decode().strip())
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue

            resp = loop.run_until_complete(handle_request(req))

            if resp:
                out = json.dumps(resp) + "\n"
                sys.stdout.buffer.write(out.encode())
                sys.stdout.buffer.flush()
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def main():
    run_server()


if __name__ == "__main__":
    main()
