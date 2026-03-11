import json
import os
from typing import Dict

from ..state import S, WS
from ..helpers import j
from .reservations import tool_reserve, tool_release, get_active_reservations
from .maintenance import tool_status


def is_hive_active(ws: str) -> bool:
    hive_path = os.path.join(ws, ".hive")
    return os.path.isdir(hive_path)


async def tool_hive_lock(args: dict) -> str:
    paths = args.get("paths", [])
    if isinstance(paths, str):
        paths = [paths]
    if not paths:
        return j(
            {
                "error": "paths required",
                "hint": "Provide file paths to lock for Hive task.",
            }
        )

    task = args.get("task", "unknown")
    ttl = args.get("ttl", 900)
    reason = f"hive:{task}"

    return await tool_reserve({"paths": paths, "ttl": ttl, "reason": reason})


async def tool_hive_unlock(args: dict) -> str:
    active = get_active_reservations()
    hive_paths = [r["path"] for r in active if r.get("reason", "").startswith("hive:")]

    if not hive_paths:
        return j({"released": [], "hint": "No Hive-related reservations found."})

    return await tool_release({"paths": hive_paths})


async def tool_hive_status_bridge(args: dict) -> str:
    from ..state import WS as current_ws

    beads_json = await tool_status(args)
    beads_data = json.loads(beads_json)

    hive_active = is_hive_active(current_ws)
    hive_info = {"active": hive_active}

    if hive_active:
        features_dir = os.path.join(current_ws, ".hive", "features")
        features = []
        if os.path.isdir(features_dir):
            features = sorted(
                name
                for name in os.listdir(features_dir)
                if os.path.isdir(os.path.join(features_dir, name))
            )
        hive_info["features"] = features

        active = get_active_reservations()
        hive_locks = [r for r in active if r.get("reason", "").startswith("hive:")]
        hive_info["locks"] = len(hive_locks)

    return j({"hive": hive_info, "beads": beads_data})


def get_bridge_tools(ws: str) -> Dict[str, dict]:
    if not is_hive_active(ws):
        return {}

    return {
        "hive_lock": {
            "fn": tool_hive_lock,
            "desc": "Reserve files for Hive task. Uses Beads Village locking (more reliable on Windows).",
            "input": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Files to lock for Hive task",
                    },
                    "task": {
                        "type": "string",
                        "description": "Hive task name (used in lock reason)",
                    },
                    "ttl": {
                        "type": "integer",
                        "description": "Seconds until expiry (default: 900)",
                    },
                },
                "required": ["paths"],
            },
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": False,
                "openWorldHint": False,
            },
        },
        "hive_unlock": {
            "fn": tool_hive_unlock,
            "desc": "Release all Hive-related file reservations.",
            "input": {"type": "object", "properties": {}, "required": []},
            "annotations": {
                "readOnlyHint": False,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": False,
            },
        },
        "hive_status_bridge": {
            "fn": tool_hive_status_bridge,
            "desc": "Combined Hive + Beads Village status. Shows features, locks, and workspace info.",
            "input": {
                "type": "object",
                "properties": {
                    "include_agents": {
                        "type": "boolean",
                        "description": "Include agent details",
                    },
                    "include_bv": {
                        "type": "boolean",
                        "description": "Include bv availability",
                    },
                },
                "required": [],
            },
            "annotations": {
                "readOnlyHint": True,
                "destructiveHint": False,
                "idempotentHint": True,
                "openWorldHint": True,
            },
        },
    }
