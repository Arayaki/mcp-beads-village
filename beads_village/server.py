"""Beads Village MCP - Multi-agent workflow with Beads + Agent Mail.

Combines:
- Beads (Steve Yegge): Git-native issue tracker for AI agents
- Agent Mail concepts: File reservations + messaging for coordination

Best practices from https://steve-yegge.medium.com/beads-best-practices-2db636b9760c
"""

import asyncio
import json
import os
import sys
from typing import Optional

from .helpers import j
from .tools import TOOLS


async def handle_request(req: dict) -> Optional[dict]:
    """Handle JSON-RPC request."""
    method = req.get("method", "")
    params = req.get("params", {})
    req_id = req.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "beads-village", "version": "2.0"},
                "instructions": """Beads Village MCP - Multi-agent task coordination (21 tools).

WORKFLOW: init() → claim() → reserve() → work → done() → restart session

RULES: init first | reserve before edit | add issues for >2min work

RESPONSE: id=ID, t=title, p=pri(0-4), s=status, f=from, b=body

TEAMS: init(team="x") to join | msg(global=true,to="all") for broadcast

CONSOLIDATED: broadcast→msg(global=true) | discover→status(include_agents=true) | ready→ls(status="ready")""",
            },
        }

    elif method == "notifications/initialized":
        return None

    elif method == "tools/list":
        tools = []
        for k, v in TOOLS.items():
            tool_def = {"name": k, "description": v["desc"], "inputSchema": v["input"]}
            if "annotations" in v:
                tool_def["annotations"] = v["annotations"]
            tools.append(tool_def)
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools}}

    elif method == "tools/call":
        name = params.get("name", "")
        args = params.get("arguments", {})

        if name in TOOLS:
            try:
                result = await TOOLS[name]["fn"](args)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": [{"type": "text", "text": result}]},
                }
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

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {
                "code": -32601,
                "message": f"Unknown tool: {name}. Available tools: {', '.join(TOOLS.keys())}",
            },
        }

    elif method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Unknown method: {method}"},
    }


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
            except json.JSONDecodeError:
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
