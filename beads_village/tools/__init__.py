from .lifecycle import tool_init, tool_claim, tool_done
from .issues import tool_add, tool_assign, tool_ls, tool_show, tool_update
from .batch import tool_batch
from .context import tool_find, tool_resume
from .reservations import tool_reserve, tool_release, tool_reservations
from .coordination import tool_reclaim
from .messaging import tool_msg, tool_inbox, tool_search_messages, tool_ack_message
from .maintenance import tool_cleanup, tool_doctor, tool_sync, tool_status
from .bv_tools import (
    tool_bv_insights,
    tool_bv_plan,
    tool_bv_priority,
    tool_bv_diff,
    tool_village_tui,
)
from .br_tools import (
    tool_search,
    tool_stale,
    tool_changelog,
    tool_graph,
    tool_defer,
    tool_undefer,
)

TOOLS = {
    "init": {
        "fn": tool_init,
        "desc": "Join workspace. MUST call first. Returns agent ID, workspace, team.",
        "input": {
            "type": "object",
            "properties": {
                "ws": {
                    "type": "string",
                    "description": "Workspace path (default: cwd)",
                },
                "team": {
                    "type": "string",
                    "description": "Team name to join (default: 'default')",
                },
                "role": {
                    "type": "string",
                    "description": "Agent role (fe/be/mobile/devops/qa). Used for task filtering.",
                },
                "leader": {
                    "type": "boolean",
                    "description": "If true, agent can assign tasks to others.",
                },
            },
            "required": [],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "claim": {
        "fn": tool_claim,
        "desc": "Atomically claim the best ready task (ranked by br scheduler). Filters by role if set. Never double-assigns.",
        "input": {"type": "object", "properties": {}, "required": []},
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    },
    "done": {
        "fn": tool_done,
        "desc": "Complete task. Refuses while acceptance items are unticked (force=true overrides). Releases files.",
        "input": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Issue ID to close"},
                "msg": {"type": "string", "description": "What was done"},
                "force": {"type": "boolean", "description": "Close even with unticked acceptance items"},
            },
            "required": ["id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "add": {
        "fn": tool_add,
        "desc": "Create issue. Use tags to assign to roles (fe/be/mobile/etc).",
        "input": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Actionable title"},
                "desc": {"type": "string", "description": "Why/what/how context"},
                "typ": {"type": "string", "description": "task|bug|feature|epic|chore"},
                "pri": {
                    "type": "integer",
                    "description": "0=critical,1=high,2=normal,3=low,4=backlog",
                },
                "tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Role tags: fe,be,mobile,devops,qa",
                },
                "deps": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "type:id format",
                },
                "parent": {"type": "string", "description": "Parent issue ID"},
                "ac": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Acceptance criteria (checklist)",
                },
            },
            "required": ["title"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    },
    "assign": {
        "fn": tool_assign,
        "desc": "Assign task to role (leader only). Adds tag and notifies team.",
        "input": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Issue ID to assign"},
                "role": {
                    "type": "string",
                    "description": "Role to assign: fe,be,mobile,devops,qa",
                },
                "notify": {
                    "type": "boolean",
                    "description": "Broadcast notification (default: true)",
                },
            },
            "required": ["id", "role"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "ls": {
        "fn": tool_ls,
        "desc": "List issues. Use status='ready' for claimable tasks (no blockers).",
        "input": {
            "type": "object",
            "properties": {
                "status": {
                    "type": "string",
                    "description": "open|closed|in_progress|ready|all",
                },
                "limit": {"type": "integer", "description": "Max results (default:10)"},
                "offset": {"type": "integer", "description": "Skip N issues"},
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
    "show": {
        "fn": tool_show,
        "desc": "Get full issue details.",
        "input": {
            "type": "object",
            "properties": {"id": {"type": "string", "description": "Issue ID"}},
            "required": ["id"],
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "cleanup": {
        "fn": tool_cleanup,
        "desc": "Remove old closed issues. Run every few days.",
        "input": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "Delete closed >N days (default:2)",
                }
            },
            "required": [],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "doctor": {
        "fn": tool_doctor,
        "desc": "Check/repair database health. Short summary; verbose=true for full report.",
        "input": {
            "type": "object",
            "properties": {"verbose": {"type": "boolean", "description": "Full br report"}},
            "required": [],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "sync": {
        "fn": tool_sync,
        "desc": "Flush DB to JSONL and import JSONL (br sync). Rarely needed: br auto-flushes.",
        "input": {"type": "object", "properties": {}, "required": []},
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "update": {
        "fn": tool_update,
        "desc": "Record plan/notes/acceptance on a task (defaults to current). Write the plan before coding.",
        "input": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "Issue ID (default: claimed task)"},
                "plan": {"type": "string", "description": "Implementation plan"},
                "note": {"type": "string", "description": "Progress note (appended)"},
                "check": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Tick acceptance items by number or unique text",
                },
                "ac": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Add acceptance items",
                },
            },
            "required": [],
        },
        "annotations": {"idempotentHint": False, "destructiveHint": False, "openWorldHint": False},
    },
    "batch": {
        "fn": tool_batch,
        "desc": "Run up to 20 tools in one call (shared session state). With queries, results are indexed and only matching chunks return. Ex: ops=[{tool:'init'},{tool:'claim'}]",
        "input": {
            "type": "object",
            "properties": {
                "ops": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string"},
                            "args": {"type": "object"},
                        },
                        "required": ["tool"],
                    },
                    "description": "Tool calls to run in order",
                },
                "queries": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Questions to answer from the results; returns only matching chunks",
                },
                "stop_on_error": {"type": "boolean", "description": "Stop at first error (default: true)"},
                "max_chars": {"type": "integer", "description": "Clip each result (default: 2000, 0=off)"},
            },
            "required": ["ops"],
        },
        "annotations": {"destructiveHint": False, "openWorldHint": True},
    },
    "find": {
        "fn": tool_find,
        "desc": "Search output that was kept out of context (any result over 4 KB is stored). ref+seq fetches one chunk.",
        "input": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What you need"},
                "ref": {"type": "integer", "description": "Stored output id (from 'stored')"},
                "seq": {"type": "integer", "description": "Chunk number, with ref"},
                "limit": {"type": "integer", "description": "Max hits (default 5)"},
            },
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "resume": {
        "fn": tool_resume,
        "desc": "Where was I? <=2 KB: current task, acceptance left, plan, my locks, unread, last errors. Use after compaction or restart.",
        "input": {"type": "object", "properties": {}},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "reclaim": {
        "fn": tool_reclaim,
        "desc": "List stale in-progress claims, or take over an abandoned one (id). Uses br coordination with live reservation + agent evidence.",
        "input": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "description": "Issue to take over. Omit to just list claims.",
                }
            },
            "required": [],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    },
    "reserve": {
        "fn": tool_reserve,
        "desc": "Lock files or glob patterns (e.g. src/auth/**) for editing. Overlapping patterns conflict.",
        "input": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Files, directories, or globs (*, **, ?) to lock",
                },
                "ttl": {
                    "type": "integer",
                    "description": "Seconds until expiry (default:600)",
                },
                "reason": {"type": "string", "description": "Why reserving"},
                "mode": {
                    "type": "string",
                    "description": "exclusive (default) or shared",
                },
                "region": {
                    "type": "string",
                    "description": "Edit scope hint (e.g., 'auth middleware lines 50-120')",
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
    "release": {
        "fn": tool_release,
        "desc": "Unlock files. Auto-released on done().",
        "input": {
            "type": "object",
            "properties": {
                "paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Files to unlock (empty=all)",
                }
            },
            "required": [],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    "reservations": {
        "fn": tool_reservations,
        "desc": "List active file locks. Check before editing.",
        "input": {"type": "object", "properties": {}, "required": []},
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    "msg": {
        "fn": tool_msg,
        "desc": "Send message. Use global=true + to='all' for team-wide broadcast.",
        "input": {
            "type": "object",
            "properties": {
                "subj": {"type": "string", "description": "Subject"},
                "body": {"type": "string", "description": "Message body"},
                "to": {"type": "string", "description": "Recipient or 'all'"},
                "thread": {
                    "type": "string",
                    "description": "Thread ID (defaults to current issue)",
                },
                "importance": {"type": "string", "description": "low|normal|high"},
                "global": {"type": "boolean", "description": "Send to all workspaces"},
                "cc": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "CC list of agent IDs",
                },
                "ack_required": {
                    "type": "boolean",
                    "description": "Request read acknowledgement (default: false)",
                },
            },
            "required": ["subj"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": False,
        },
    },
    "inbox": {
        "fn": tool_inbox,
        "desc": "Get messages. Hides own, duplicate, and low-importance notices (all=true shows them).",
        "input": {
            "type": "object",
            "properties": {
                "n": {"type": "integer", "description": "Max messages (default:5)"},
                "unread": {"type": "boolean", "description": "Unread only"},
                "global": {"type": "boolean", "description": "Include cross-workspace"},
                "thread": {"type": "string", "description": "Filter by thread ID"},
                "all": {"type": "boolean", "description": "Include own/duplicate/low messages"},
            },
            "required": [],
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    "search_messages": {
        "fn": tool_search_messages,
        "desc": "FTS5 search across message subjects and bodies.",
        "input": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query text"},
                "status": {
                    "type": "string",
                    "description": "all (default), unread, acked",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results (default: 10)",
                },
            },
            "required": ["query"],
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    "ack_message": {
        "fn": tool_ack_message,
        "desc": "Acknowledge a message. Auto-sends reply to sender.",
        "input": {
            "type": "object",
            "properties": {
                "id": {
                    "type": "integer",
                    "description": "Message ID to acknowledge",
                }
            },
            "required": ["id"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": False,
        },
    },
    "status": {
        "fn": tool_status,
        "desc": "Workspace overview. Use include_agents=true for team discovery, include_bv=true for bv status.",
        "input": {
            "type": "object",
            "properties": {
                "include_agents": {
                    "type": "boolean",
                    "description": "Include detailed agent/workspace info (replaces discover)",
                },
                "include_stats": {
                    "type": "boolean",
                    "description": "Bytes raw vs sent per tool (context saved)",
                },
                "include_bv": {
                    "type": "boolean",
                    "description": "Include bv tool availability (replaces bv_status)",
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
    "bv_insights": {
        "fn": tool_bv_insights,
        "desc": "Graph analysis: bottlenecks, keystones, cycles, PageRank, Betweenness.",
        "input": {"type": "object", "properties": {}, "required": []},
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "bv_plan": {
        "fn": tool_bv_plan,
        "desc": "Parallel execution plan with tracks.",
        "input": {"type": "object", "properties": {}, "required": []},
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "bv_priority": {
        "fn": tool_bv_priority,
        "desc": "Priority recommendations based on graph analysis.",
        "input": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Max issues to return (default 5)",
                }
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
    "bv_diff": {
        "fn": tool_bv_diff,
        "desc": "Compare issue changes between git revisions.",
        "input": {
            "type": "object",
            "properties": {
                "since": {
                    "type": "string",
                    "description": "Start revision (commit SHA, tag, branch, or date)",
                },
                "as_of": {
                    "type": "string",
                    "description": "End revision (default: current state)",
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
    "village_tui": {
        "fn": tool_village_tui,
        "desc": "Launch Beads Village Dashboard TUI in new terminal. Shows teams, agents, tasks, locks, messages with live updates.",
        "input": {"type": "object", "properties": {}, "required": []},
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": False,
            "openWorldHint": True,
        },
    },
    # --- extra br tools ---
    "search": {
        "fn": tool_search,
        "desc": "Full-text search issues by query.",
        "input": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query text"},
                "status": {
                    "type": "string",
                    "description": "Filter: open|closed|in_progress|all",
                },
                "label": {"type": "string", "description": "Filter by label"},
                "limit": {
                    "type": "integer",
                    "description": "Max results (default: 20)",
                },
            },
            "required": ["query"],
        },
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "stale": {
        "fn": tool_stale,
        "desc": "Find stale issues not updated in N days.",
        "input": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "description": "Days threshold (default: 30)",
                },
                "status": {"type": "string", "description": "Filter by status"},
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
    "changelog": {
        "fn": tool_changelog,
        "desc": "Generate changelog from closed issues.",
        "input": {
            "type": "object",
            "properties": {
                "since": {
                    "type": "string",
                    "description": "Start date (RFC3339 or relative)",
                },
                "since_tag": {"type": "string", "description": "Git tag to start from"},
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
    "graph": {
        "fn": tool_graph,
        "desc": "Visualize dependency graph.",
        "input": {
            "type": "object",
            "properties": {
                "issue": {
                    "type": "string",
                    "description": "Root issue ID (omit for all)",
                },
                "compact": {"type": "boolean", "description": "Compact view"},
                "all": {"type": "boolean", "description": "Include closed issues"},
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
    "defer": {
        "fn": tool_defer,
        "desc": "Defer issues (schedule for later).",
        "input": {
            "type": "object",
            "properties": {
                "ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Issue IDs to defer",
                },
                "until": {
                    "type": "string",
                    "description": "Defer until date (RFC3339 or relative)",
                },
            },
            "required": ["ids"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
    "undefer": {
        "fn": tool_undefer,
        "desc": "Undefer issues (make ready again).",
        "input": {
            "type": "object",
            "properties": {
                "ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Issue IDs to undefer",
                },
            },
            "required": ["ids"],
        },
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        },
    },
}



__all__ = [
    "TOOLS",
    "tool_init",
    "tool_claim",
    "tool_done",
    "tool_add",
    "tool_assign",
    "tool_ls",
    "tool_show",
    "tool_update",
    "tool_batch",
    "tool_find",
    "tool_resume",
    "tool_reserve",
    "tool_release",
    "tool_reservations",
    "tool_reclaim",
    "tool_msg",
    "tool_inbox",
    "tool_search_messages",
    "tool_ack_message",
    "tool_cleanup",
    "tool_doctor",
    "tool_sync",
    "tool_status",
    "tool_bv_insights",
    "tool_bv_plan",
    "tool_bv_priority",
    "tool_bv_diff",
    "tool_village_tui",
    "tool_search",
    "tool_stale",
    "tool_changelog",
    "tool_graph",
    "tool_defer",
    "tool_undefer",
]


# Output schemas for tools that always return a JSON object. Kept loose
# (no "required", extra keys allowed) so error objects also conform.
def _obj(**props):
    return {"type": "object", "properties": props}


_S = {"type": "string"}
_I = {"type": "integer"}
_B = {"type": "boolean"}
_ISSUE_ROW = _obj(id=_S, t=_S, p=_I, s=_S)

_OUTPUT_SCHEMAS = {
    "init": _obj(ok=_I, agent=_S, ws=_S, team=_S, role={"type": ["string", "null"]}, is_leader=_B),
    "claim": _obj(ok=_I, id=_S, t=_S, p=_I, s=_S, tags={"type": "array", "items": _S}, score={"type": "number"}, msg=_S),
    "done": _obj(ok=_I, done=_I),
    "add": _obj(id=_S, t=_S, p=_I, typ=_S, tags={"type": "array", "items": _S}),
    "ls": _obj(items={"type": "array", "items": _ISSUE_ROW}, total=_I, count=_I, offset=_I, has_more=_B),
    "reserve": _obj(granted={"type": "array", "items": _S}, conflicts={"type": "array", "items": {"type": "object"}}, expires={"type": ["string", "null"]}),
    "release": _obj(released={"type": "array", "items": _S}),
    "reclaim": _obj(ok=_I, id=_S, claims={"type": "array", "items": {"type": "object"}}, reclaimable={"type": "array", "items": _S}),
    "status": _obj(agent=_S, ws=_S, team=_S, open=_I, reserved=_I),
}

_OUTPUT_SCHEMAS["resume"] = _obj(agent={"type": "object"}, tasks={"type": "array", "items": {"type": "object"}}, ac_left={"type": "array", "items": _S}, more={"type": "array", "items": _S})
_OUTPUT_SCHEMAS["update"] = _obj(ok=_I, id=_S, ac_left={"type": "array", "items": _S})
_OUTPUT_SCHEMAS["batch"] = _obj(ok=_I, ran=_I, of=_I, failed=_I, results={"type": "array", "items": {"type": "object"}})
_OUTPUT_SCHEMAS["done"] = _obj(ok=_I, done=_I, ac_left={"type": "array", "items": _S})

for _name, _schema in _OUTPUT_SCHEMAS.items():
    TOOLS[_name]["output"] = _schema

# Tools that only work when an optional binary is installed. The server hides
# them from tools/list when the binary is missing (they still answer if called).
for _name in ("bv_insights", "bv_plan", "bv_priority", "bv_diff"):
    TOOLS[_name]["requires"] = "bv"

# Output gate params (read by the server for every tool; advertised on the
# tools most likely to return big results to keep tools/list small).
_INTENT = {"type": "string", "description": "What you need; results over 4 KB return only matching parts"}
for _name in ("ls", "show", "search", "changelog", "graph", "inbox"):
    TOOLS[_name]["input"].setdefault("properties", {})["intent"] = _INTENT
