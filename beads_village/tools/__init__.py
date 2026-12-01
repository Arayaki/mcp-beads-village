from ..safety import AGENT_PATTERN, ID_PATTERN, ROLE_PATTERN, TEAM_PATTERN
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

# ---- input schema conventions (see docs/THREAT-MODEL.md, "Tool arguments") ----
# dispatch.call_tool validates every call against these schemas before a tool
# runs. Subset supported: type, properties, required, additionalProperties
# (unknown arguments are rejected), items, anyOf, enum, minimum/maximum,
# minLength/maxLength, pattern (implicitly anchored), minItems/maxItems.
# Rules: null means "omitted"; booleans are strict; integers also accept
# numeric strings ("10") for clients that send numbers as text; strings may
# not contain NUL. Bounds are sanity limits: a tool may clamp further.
MAX_TEXT = 50_000  # long free text: desc, plan, note, body
LABEL_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}"
DEP_PATTERN = r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}"
STATUS_PATTERN = r"[a-z_]{1,32}"
TOOL_NAME_PATTERN = r"[a-z_]{1,32}"
# Values that become one argv token for br/bv: must not start with "-".
NO_LEADING_DASH = r"[^-\s\x00-\x1f][^\x00-\x1f]*"


def _ID(description: str) -> dict:
    return {"type": "string", "pattern": ID_PATTERN, "description": description}


TOOLS = {
    "init": {
        "fn": tool_init,
        "desc": "Join workspace. MUST call first. Returns agent ID, workspace, team.",
        "input": {
            "type": "object",
            "properties": {
                "ws": {
                    "type": "string",
                    "maxLength": 4096,
                    "description": "Workspace path (default: cwd). Must be inside the startup workspace or BEADS_ALLOWED_WS.",
                },
                "team": {
                    "type": "string",
                    "pattern": TEAM_PATTERN,
                    "description": "Team name to join (default: 'default'). Letters, digits, . _ -",
                },
                "role": {
                    "type": "string",
                    "pattern": ROLE_PATTERN,
                    "description": "Agent role (fe/be/mobile/devops/qa). Used for task filtering.",
                },
                "leader": {
                    "type": "boolean",
                    "description": "If true, agent can assign tasks to others.",
                },
                "start_tui": {
                    "type": "boolean",
                    "description": "Deprecated, ignored. Use village_tui().",
                },
            },
            "required": [],
            "additionalProperties": False,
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
        "input": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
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
                "id": _ID("Issue ID to close"),
                "msg": {"type": "string", "maxLength": MAX_TEXT, "description": "What was done"},
                "force": {"type": "boolean", "description": "Close even with unticked acceptance items"},
            },
            "required": ["id"],
            "additionalProperties": False,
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
                "title": {"type": "string", "minLength": 1, "maxLength": 1000, "description": "Actionable title"},
                "desc": {"type": "string", "maxLength": MAX_TEXT, "description": "Why/what/how context"},
                "typ": {
                    "type": "string",
                    "enum": ["task", "bug", "feature", "epic", "chore"],
                    "description": "task|bug|feature|epic|chore",
                },
                "pri": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 4,
                    "description": "0=critical,1=high,2=normal,3=low,4=backlog",
                },
                "tags": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {"type": "string", "pattern": LABEL_PATTERN},
                    "description": "Role tags: fe,be,mobile,devops,qa",
                },
                "deps": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {"type": "string", "pattern": DEP_PATTERN},
                    "description": "type:id format",
                },
                "parent": _ID("Parent issue ID"),
                "ac": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1, "maxLength": 1000},
                    "description": "Acceptance criteria (checklist)",
                },
            },
            "required": ["title"],
            "additionalProperties": False,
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
                "id": _ID("Issue ID to assign"),
                "role": {
                    "type": "string",
                    "pattern": ROLE_PATTERN,
                    "description": "Role to assign: fe,be,mobile,devops,qa",
                },
                "notify": {
                    "type": "boolean",
                    "description": "Broadcast notification (default: true)",
                },
            },
            "required": ["id", "role"],
            "additionalProperties": False,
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
                    "enum": ["open", "closed", "in_progress", "ready", "all"],
                    "description": "open|closed|in_progress|ready|all",
                },
                "limit": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "Max results (default:10, server caps at 50)"},
                "offset": {"type": "integer", "minimum": 0, "maximum": 1000000, "description": "Skip N issues"},
            },
            "required": [],
            "additionalProperties": False,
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
            "properties": {"id": _ID("Issue ID")},
            "required": ["id"],
            "additionalProperties": False,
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
        "desc": "Prune stored tool output, mail (workspace and team) and expired file locks older than N days. Unacked ack_required mail is kept up to 4N days. Closed issues are deleted only with issues=true.",
        "input": {
            "type": "object",
            "properties": {
                "days": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 3650,
                    "description": "Keep N days of stored output and mail (default:2)",
                },
                "issues": {
                    "type": "boolean",
                    "description": "Also delete closed issues older than N days (needs days>=1; default off)",
                },
            },
            "required": [],
            "additionalProperties": False,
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
        "desc": "Check database health (read-only). repair=true rebuilds the DB from JSONL. Short summary; verbose=true for full report.",
        "input": {
            "type": "object",
            "properties": {
                "verbose": {"type": "boolean", "description": "Full br report"},
                "repair": {"type": "boolean", "description": "Run br doctor --repair (default off)"},
            },
            "required": [],
            "additionalProperties": False,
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
        "desc": "Flush DB to JSONL and import JSONL (br sync). Rarely needed: br auto-flushes. The import is refused when it would change the owner or status of a claimed issue; after reviewing the JSONL, accept=[ids] with digest=<the digest the refusal gave> imports exactly those ids and exactly the bytes that digest names (if a claimed issue would change and the file changed since, it is refused again with its new digest; refused for an agent that holds a claim). accept and digest go together.",
        "input": {
            "type": "object",
            "properties": {
                "accept": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 100,
                    "items": {"type": "string", "pattern": ID_PATTERN},
                    "description": "Issue IDs from a refused import that you reviewed and accept (needs digest)",
                },
                "digest": {
                    "type": "string",
                    "pattern": "[0-9a-f]{64}",
                    "description": "The digest the refusal gave: sha256 of the JSONL bytes (and history) you reviewed. Read the diff after the refusal, then send it back (needs accept)",
                },
            },
            "required": [],
            "dependentRequired": {"accept": ["digest"], "digest": ["accept"]},
            "additionalProperties": False,
        },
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
                "id": _ID("Issue ID (default: claimed task)"),
                "plan": {"type": "string", "maxLength": MAX_TEXT, "description": "Implementation plan"},
                "note": {"type": "string", "maxLength": MAX_TEXT, "description": "Progress note (appended)"},
                "check": {
                    "type": "array",
                    "maxItems": 50,
                    # a number (1-based, as the guides show: check=[1]) or unique text
                    "items": {
                        "anyOf": [
                            {"type": "string", "minLength": 1, "maxLength": 1000},
                            {"type": "integer", "minimum": 1, "maximum": 1000},
                        ]
                    },
                    "description": "Tick acceptance items by number or unique text",
                },
                "ac": {
                    "type": "array",
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1, "maxLength": 1000},
                    "description": "Add acceptance items",
                },
            },
            "required": [],
            "additionalProperties": False,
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
                    "minItems": 1,
                    "maxItems": 20,
                    "items": {
                        "anyOf": [
                            {"type": "string", "pattern": TOOL_NAME_PATTERN},
                            {
                                "type": "object",
                                "properties": {
                                    "tool": {"type": "string", "pattern": TOOL_NAME_PATTERN},
                                    "args": {"type": "object"},
                                },
                                "required": ["tool"],
                                "additionalProperties": False,
                            },
                        ]
                    },
                    "description": "Tool calls to run in order: {tool, args} or just a tool name",
                },
                "queries": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {"type": "string", "maxLength": 500},
                    "description": "Questions to answer from the results; returns only matching chunks",
                },
                "stop_on_error": {"type": "boolean", "description": "Stop at first error (default: true)"},
                "max_chars": {"type": "integer", "minimum": 0, "maximum": 100000, "description": "Clip each result (default: 2000, 0=off)"},
            },
            "required": ["ops"],
            "additionalProperties": False,
        },
        "annotations": {"destructiveHint": False, "openWorldHint": True},
    },
    "find": {
        "fn": tool_find,
        "desc": "Search output that was kept out of context (any result over 4 KB is stored). ref+seq fetches one chunk.",
        "input": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "maxLength": 500, "description": "What you need"},
                "ref": {"type": "integer", "minimum": 1, "maximum": 2147483647, "description": "Stored output id (from 'stored')"},
                "seq": {"type": "integer", "minimum": 0, "maximum": 1000000, "description": "Chunk number, with ref"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100, "description": "Max hits (default 5, capped at 10)"},
            },
            "required": [],
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "resume": {
        "fn": tool_resume,
        "desc": "Where was I? <=2 KB: current task, acceptance left, plan, my locks, unread, last errors. Use after compaction or restart.",
        "input": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
    },
    "reclaim": {
        "fn": tool_reclaim,
        "desc": "List stale in-progress claims, or take over an abandoned one (id). Uses br coordination with live reservation + agent evidence.",
        "input": {
            "type": "object",
            "properties": {
                "id": _ID("Issue to take over. Omit to just list claims."),
            },
            "required": [],
            "additionalProperties": False,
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
                    "minItems": 1,
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1, "maxLength": 1024},
                    "description": "Files, directories, or globs (*, **, ?) to lock",
                },
                "ttl": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3600,
                    "description": "Seconds until expiry (default:600, max 3600)",
                },
                "reason": {"type": "string", "maxLength": 500, "description": "Why reserving"},
                "mode": {
                    "type": "string",
                    "enum": ["exclusive", "shared"],
                    "description": "exclusive (default) or shared",
                },
                "region": {
                    "type": "string",
                    "maxLength": 500,
                    "description": "Edit scope hint (e.g., 'auth middleware lines 50-120')",
                },
            },
            "required": ["paths"],
            "additionalProperties": False,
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
                    "maxItems": 50,
                    "items": {"type": "string", "minLength": 1, "maxLength": 1024},
                    "description": "Files to unlock (empty=all)",
                }
            },
            "required": [],
            "additionalProperties": False,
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
        "input": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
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
                "subj": {"type": "string", "minLength": 1, "maxLength": 500, "description": "Subject"},
                "body": {"type": "string", "maxLength": MAX_TEXT, "description": "Message body"},
                "to": {"type": "string", "pattern": AGENT_PATTERN, "description": "Recipient agent id or 'all'"},
                "thread": {
                    "type": "string",
                    "maxLength": 128,
                    "description": "Thread ID (defaults to current issue)",
                },
                "importance": {
                    "type": "string",
                    "enum": ["low", "normal", "high"],
                    "description": "low|normal|high",
                },
                "global": {"type": "boolean", "description": "Send to all workspaces"},
                "cc": {
                    "type": "array",
                    "maxItems": 20,
                    "items": {"type": "string", "pattern": AGENT_PATTERN},
                    "description": "CC list of agent IDs",
                },
                "ack_required": {
                    "type": "boolean",
                    "description": "Request read acknowledgement (default: false)",
                },
            },
            "required": ["subj"],
            "additionalProperties": False,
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
                "n": {"type": "integer", "minimum": 1, "maximum": 1000, "description": "Max messages (default:5)"},
                "unread": {"type": "boolean", "description": "Unread only"},
                "global": {"type": "boolean", "description": "Include cross-workspace"},
                "thread": {"type": "string", "maxLength": 128, "description": "Filter by thread ID"},
                "all": {"type": "boolean", "description": "Include own/duplicate/low messages"},
            },
            "required": [],
            "additionalProperties": False,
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
                "query": {"type": "string", "minLength": 1, "maxLength": 500, "description": "Search query text"},
                "status": {
                    "type": "string",
                    "enum": ["all", "unread", "acked"],
                    "description": "all (default), unread, acked",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "description": "Max results (default: 10)",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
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
                    "minimum": 1,
                    "maximum": 9007199254740991,
                    "description": "Message ID to acknowledge",
                },
                "global": {
                    "type": "boolean",
                    "description": "true = team mailbox, false = workspace mailbox. Omit unless the id exists in both",
                },
            },
            "required": ["id"],
            "additionalProperties": False,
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
            "additionalProperties": False,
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
        "input": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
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
        "input": {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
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
                    "minimum": 1,
                    "maximum": 1000,
                    "description": "Max issues to return (default 5)",
                }
            },
            "required": [],
            "additionalProperties": False,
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
                    "pattern": NO_LEADING_DASH,
                    "maxLength": 200,
                    "description": "Start revision (commit SHA, tag, branch, or date)",
                },
                "as_of": {
                    "type": "string",
                    "pattern": NO_LEADING_DASH,
                    "maxLength": 200,
                    "description": "End revision (default: current state)",
                },
            },
            "required": [],
            "additionalProperties": False,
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
        "input": {
            "type": "object",
            "properties": {
                "recipe": {
                    "type": "string",
                    "enum": ["default", "actionable", "recent", "blocked", "high-impact", "stale"],
                    "description": "Filter preset",
                }
            },
            "required": [],
            "additionalProperties": False,
        },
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
                "query": {"type": "string", "minLength": 1, "maxLength": 1000, "description": "Search query text"},
                "status": {
                    "type": "string",
                    "enum": ["open", "closed", "in_progress", "all"],
                    "description": "Filter: open|closed|in_progress|all",
                },
                "label": {"type": "string", "pattern": LABEL_PATTERN, "description": "Filter by label"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "description": "Max results (default: 20)",
                },
            },
            "required": ["query"],
            "additionalProperties": False,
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
                    "minimum": 1,
                    "maximum": 3650,
                    "description": "Days threshold (default: 30)",
                },
                "status": {"type": "string", "pattern": STATUS_PATTERN, "description": "Filter by status"},
            },
            "required": [],
            "additionalProperties": False,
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
                    "pattern": NO_LEADING_DASH,
                    "maxLength": 100,
                    "description": "Start date (RFC3339 or relative)",
                },
                "since_tag": {
                    "type": "string",
                    "pattern": NO_LEADING_DASH,
                    "maxLength": 200,
                    "description": "Git tag to start from",
                },
            },
            "required": [],
            "additionalProperties": False,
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
                "issue": _ID("Root issue ID (omit for all)"),
                "compact": {"type": "boolean", "description": "Compact view"},
                "all": {"type": "boolean", "description": "Include closed issues"},
            },
            "required": [],
            "additionalProperties": False,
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
        "desc": "Defer issues (schedule for later). Owner only: refused if any id is claimed by another agent.",
        "input": {
            "type": "object",
            "properties": {
                "ids": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 50,
                    "items": {"type": "string", "pattern": ID_PATTERN},
                    "description": "Issue IDs to defer",
                },
                "until": {
                    "type": "string",
                    "pattern": NO_LEADING_DASH,
                    "maxLength": 64,
                    "description": "Defer until date (RFC3339 or relative)",
                },
            },
            "required": ["ids"],
            "additionalProperties": False,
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
        "desc": "Undefer issues (make ready again). Owner only: refused if any id is claimed by another agent.",
        "input": {
            "type": "object",
            "properties": {
                "ids": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 50,
                    "items": {"type": "string", "pattern": ID_PATTERN},
                    "description": "Issue IDs to undefer",
                },
            },
            "required": ["ids"],
            "additionalProperties": False,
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

# Output gate params. Every tool except those that budget their own output
# takes `intent` and `full`; they are part of the schema so dispatch validates
# them like any other argument (`full` must be the boolean true, never "false").
# The six tools most likely to return big results get the long descriptions.
UNGATED = frozenset({"find", "resume"})
_INTENT = {"type": "string", "maxLength": 500, "description": "What you need; results over 4 KB return only matching parts"}
_FULL = {"type": "boolean", "description": "Return the whole result, skip the 4 KB store"}
_BIG = ("ls", "show", "search", "changelog", "graph", "inbox")
for _name, _tool in TOOLS.items():
    if _name in UNGATED:
        continue
    _props = _tool["input"].setdefault("properties", {})
    if _name in _BIG:
        _props["intent"], _props["full"] = dict(_INTENT), dict(_FULL)
    else:
        _props["intent"] = {"type": "string", "maxLength": 500}
        _props["full"] = {"type": "boolean"}
