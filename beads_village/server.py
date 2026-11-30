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
import logging
import os
import sys
from typing import Any, BinaryIO, Dict, Optional, Tuple

from . import __version__
from .helpers import j
from .dispatch import call_tool
from .tools import TOOLS, UNGATED
from .resources import list_resources, read_resource

log = logging.getLogger("beads_village")

SERVER_NAME = "beads-village"

# Newest first. Modern versions use per-request _meta, legacy ones use initialize.
MODERN_VERSIONS = ["2026-07-28"]
LEGACY_VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"]
SUPPORTED_VERSIONS = MODERN_VERSIONS + LEGACY_VERSIONS

META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_INVALID_PARAMS = -32602
ERR_METHOD_NOT_FOUND = -32601
ERR_INTERNAL = -32603

# One request is one line. A line longer than this is refused and skipped; the
# reader never holds more than this many bytes of it (see `read_line`).
MAX_LINE_BYTES = 8 * 1024 * 1024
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


def _shown(v: Any, limit: int = 64) -> str:
    """A wire value as it may appear in an error message: short, and `?` unless
    it is a string. Never echoes a request-sized value back to the client."""
    if isinstance(v, str):
        return v if len(v) <= limit else v[:limit] + "..."
    return "?"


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
_UNGATED = UNGATED


_UNSTORED_HEAD = 2400  # bytes of the output shown when the store cannot be used


def _unstored(name: str, text: str, size: int) -> str:
    """The stand-in when the store cannot be used (not ours, disk full, ...):
    a clipped head, never the whole output. full=true still returns it all."""
    return j({
        "warning": "output store unavailable; showing the start only",
        "bytes": size,
        "head": text.encode("utf-8", "replace")[:_UNSTORED_HEAD].decode("utf-8", "ignore"),
        "hint": f"Pass full=true to {name} to get everything.",
    })


def _gate(name: str, text: str, intent: str, full: bool) -> str:
    """Run, then replace: big results go to the FTS5 store, not the context.

    The agent gets the chunks that best match `intent` (or the first ones),
    a ref, and how to fetch more. Every call is journaled for stats/resume.
    If the store cannot be used the result is clipped, not passed through
    (the store is an optimisation; it must not make a big reply bigger).
    """
    from . import context_store as cs

    out, stored = text, False
    if not full and name not in _UNGATED:
        try:
            rep = cs.replace_large(name, text, intent)
            if rep is not None:
                out, stored = j(rep), True
        except Exception as e:  # noqa: BLE001
            log.warning("output store unavailable: %r", e)
            size = cs.blen(text)
            if size > cs.OUTPUT_CAP:
                out = _unstored(name, text, size)
    err = ""
    try:
        data = json.loads(text)
        if isinstance(data, dict) and data.get("error") and data.get("ok") != 1:
            err = str(data["error"])
    except (ValueError, TypeError, RecursionError):
        pass
    cs.log_call(name, cs.blen(text), cs.blen(out), stored, err)  # swallows its own errors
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
    args = params.get("arguments")

    # `name` comes from the wire: an unhashable value must not reach `in TOOLS`.
    if not isinstance(name, str) or name not in TOOLS:
        # Spec: unknown tool is an Invalid params protocol error.
        return _error(
            req_id,
            ERR_INVALID_PARAMS,
            f"Unknown tool: {_shown(name)}. Available tools: {', '.join(TOOLS.keys())}",
        )

    # Validation, intent/full handling and error scrubbing live in dispatch.
    out = await call_tool(name, args)
    if out.ok:
        _heartbeat()
        text = _gate(name, out.text, out.intent, out.full)
    else:
        text = out.text
    return {"jsonrpc": "2.0", "id": req_id, "result": _tool_result(text)}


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
        uri = params.get("uri", "")
        contents = read_resource(uri)
        if contents is None:
            return _error(req_id, -32002, f"Resource not found: {_shown(uri)}")
        return {"jsonrpc": "2.0", "id": req_id, "result": {"contents": contents}}

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    return _error(req_id, ERR_METHOD_NOT_FOUND, f"Unknown method: {_shown(method)}")


def _is_wire_id(v: Any) -> bool:
    return v is None or isinstance(v, str) or (isinstance(v, int) and not isinstance(v, bool))


async def handle_request(req: dict) -> Optional[dict]:
    """Handle one JSON-RPC message. Returns None for notifications."""
    if not isinstance(req, dict):
        return _error(None, ERR_INVALID_REQUEST, "Invalid Request")

    method = req.get("method", "")
    params = req.get("params") or {}
    req_id = req.get("id")

    # Notifications (no id) never get a response.
    if "id" not in req:
        return None

    # The id is echoed back, so it must be a plain scalar (JSON-RPC: string,
    # integer or null). Anything else could be a deep or huge value of the
    # client's choosing: refuse it before it reaches any reply.
    if not _is_wire_id(req_id):
        return _error(None, ERR_INVALID_REQUEST, "Invalid Request")
    if not isinstance(method, str):
        return _error(req_id, ERR_INVALID_REQUEST, "Invalid Request")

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


def _no_constant(name: str) -> Any:
    raise ValueError(f"non-finite number {name}")  # NaN / Infinity are not JSON


def _finite_float(text: str) -> float:
    v = float(text)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError("number out of range")  # 1e999 would otherwise become inf
    return v


async def handle_line(raw: bytes) -> Optional[dict]:
    """One input line -> the reply to send, or None for a blank line or a
    notification. Never raises: no line may stop the server. A line that does
    not parse is -32700 (id null); a failure while handling is -32603."""
    raw = raw.strip()
    if not raw:
        return None
    try:
        # RecursionError (deep nesting) and MemoryError are not ValueErrors.
        req = json.loads(raw.decode("utf-8"), parse_constant=_no_constant, parse_float=_finite_float)
    except (ValueError, RecursionError, MemoryError):
        return _error(None, ERR_PARSE, "Parse error")
    try:
        return await handle_request(req)
    except Exception as e:  # noqa: BLE001 - one bad request must not end the session
        log.error("request failed: %r", e, exc_info=True)  # detail stays on stderr
        rid = req.get("id") if isinstance(req, dict) else None
        return _error(rid if _is_wire_id(rid) else None, ERR_INTERNAL, "Internal error")


def read_line(stream: BinaryIO, cap: int = MAX_LINE_BYTES) -> Tuple[Optional[bytes], bool]:
    """Read one line without ever holding more than `cap` bytes of it.

    Returns (line, False) for a line of at most `cap` bytes (newline
    included), (None, True) for a longer one (the rest is read and dropped in
    `cap`-sized pieces, so the stream is in sync again after its newline), and
    (None, False) at end of input.
    """
    line = stream.readline(cap)
    if not line:
        return None, False
    if line.endswith(b"\n") or len(line) < cap:
        return line, False
    while True:  # oversize: drain up to the next newline
        rest = stream.readline(cap)
        if not rest or rest.endswith(b"\n"):
            return None, True


def _encode(resp: dict) -> bytes:
    try:
        return (json.dumps(resp) + "\n").encode()
    except (ValueError, TypeError, RecursionError):
        # A reply that cannot be serialised must not end the session either.
        rid = resp.get("id") if isinstance(resp, dict) else None
        fallback = _error(rid if _is_wire_id(rid) else None, ERR_INTERNAL, "Internal error")
        return (json.dumps(fallback) + "\n").encode()


def serve(rd: BinaryIO, wr: BinaryIO) -> None:
    """The request loop over two binary streams."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        while True:
            line, oversize = read_line(rd)
            if oversize:
                resp: Optional[dict] = _error(
                    None, ERR_INVALID_REQUEST, f"Request too large (limit {MAX_LINE_BYTES} bytes)"
                )
            elif line is None:
                break
            else:
                resp = loop.run_until_complete(handle_line(line))
            if resp:
                try:
                    wr.write(_encode(resp))
                    wr.flush()
                except (BrokenPipeError, OSError):
                    break  # the client is gone
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()


def run_server():
    """Run MCP server on stdio."""
    import warnings

    warnings.filterwarnings("ignore")

    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

    serve(sys.stdin.buffer, sys.stdout.buffer)


def main():
    run_server()


if __name__ == "__main__":
    main()
