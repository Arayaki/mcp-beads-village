import json
import os
import re
from datetime import datetime, timedelta
from typing import Optional, List

from .. import state as _state
from ..state import AGENT, S, get_available_teams, mail_dir, reservation_dir
from ..helpers import j, path_hash
from ..agent_registry import get_registry, AgentInfo
from .messaging import send_msg
from .reservations import cleanup_expired_reservations


_backend = None

# Matches only a real "workspace already set up" error, e.g. br's
# ALREADY_INITIALIZED code or bd's "already initialized". A loose "already"
# check also matched unrelated failures like "recovery already failed".
_ALREADY_INIT_RE = re.compile(r"already[ _]initiali[sz]ed", re.IGNORECASE)


def _issue_tags(issue: dict) -> List[str]:
    """Role tags of an issue. bd and br both return them as "labels"."""
    return issue.get("labels") or issue.get("tags") or []


def _get_backend():
    from ..cli_backend import BeadsBackend, detect_backend

    global _backend
    if _backend is None or _backend.working_dir != _state.WS:
        backend_type = detect_backend()
        _backend = BeadsBackend(backend_type, working_dir=_state.WS)
    return _backend


async def bd(*args, timeout: float = 30.0) -> dict:
    """Run beads CLI command. Uses detected backend (bd or br)."""
    return _get_backend().run(*args, timeout=timeout)


def register_agent(capabilities: List[str] = None) -> dict:
    """Register this agent in the team registry.

    Other agents in the same team can discover us and see what workspace we're in.
    """
    from ..state import agent_registry_dir

    reg_file = os.path.join(agent_registry_dir(), f"{AGENT}.json")

    registration = {
        "agent": AGENT,
        "ws": _state.WS,
        "team": _state.TEAM,
        "capabilities": capabilities or ["general"],
        "registered": datetime.now().isoformat(),
        "last_seen": datetime.now().isoformat(),
    }

    with open(reg_file, "w", encoding="utf-8") as f:
        json.dump(registration, f)

    return registration


async def tool_init(args: dict) -> str:
    """Initialize/join a beads workspace with actionable errors.

    Each workspace (BE/FE/Mobile) has its own isolated:
    - .beads/ (task database)
    - .mail/ (messages between agents in this workspace)
    - .reservations/ (file locks)

    Args:
        ws: Workspace directory to join. Each workspace is independent.
        team: Team/project name to join. Can switch teams at runtime.
        role: Agent role (fe/be/mobile/devops/qa/etc). Used for task filtering.
        leader: If True, this agent can assign tasks to others.
        start_tui: Deprecated/no-op. Kept for backward compatibility; use village_tui() manually.
    """
    if args.get("ws"):
        _state.WS = os.path.abspath(args["ws"])

    if args.get("team"):
        _state.TEAM = args["team"]

    if args.get("role"):
        S.role = args["role"].lower().strip()

    if args.get("leader"):
        S.is_leader = bool(args["leader"])

    if not os.path.isdir(_state.WS):
        available_teams = get_available_teams()
        return j(
            {
                "error": f"workspace not found: {_state.WS}",
                "hint": "Provide a valid directory path with ws parameter, or ensure current directory exists.",
                "available_teams": available_teams,
            }
        )

    init_args = ["init"]
    local_beads = os.path.join(_state.WS, ".beads")
    try:
        is_br = _get_backend().binary == "br"
    except FileNotFoundError:
        is_br = False  # bd() below reports the missing CLI
    if is_br and not os.path.isdir(local_beads):
        # br auto-discovers .beads/ in parent dirs (e.g. ~/.beads). Pin the
        # database to this workspace so we never write into an ancestor's DB.
        init_args += ["--db", os.path.join(local_beads, "beads.db")]

    result = await bd(*init_args)
    if result.get("error"):
        err_msg = str(result.get("error", ""))
        if not _ALREADY_INIT_RE.search(err_msg):
            return j(
                {
                    "error": err_msg,
                    "hint": "Ensure beads CLI is installed. Recommended: br (Rust) via cargo install --git https://github.com/Dicklesworthstone/beads_rust ; alternative: bd (Go) via go install github.com/steveyegge/beads/cmd/bd@latest",
                }
            )

    mail_dir()
    reservation_dir()

    cleanup_expired_reservations()

    capabilities = ["general"]
    if S.role:
        capabilities.append(S.role)
    if S.is_leader:
        capabilities.append("leader")
    register_agent(capabilities=capabilities)

    S.team = _state.TEAM
    registry = get_registry(_state.WS)
    agent_info = AgentInfo(
        agent_id=AGENT,
        team=S.team,
        role=S.role,
        workspace=_state.WS,
        is_leader=S.is_leader,
        current_task=S.current_task,
    )
    registry.register(agent_info)

    role_info = f" (role={S.role})" if S.role else ""
    leader_info = " [LEADER]" if S.is_leader else ""
    await send_msg(
        "join", f"Agent {AGENT}{role_info}{leader_info} joined workspace {_state.WS}"
    )

    await send_msg(
        "join",
        f"Agent {AGENT}{role_info}{leader_info} joined workspace {_state.WS}",
        global_broadcast=True,
    )

    available_teams = get_available_teams()

    # Backward-compatible no-op: keep accepting start_tui without auto-launching.
    # Dashboard launch is now manual-only via village_tui().
    tui_started = False

    return j(
        {
            "ok": 1,
            "agent": AGENT,
            "ws": _state.WS,
            "team": _state.TEAM,
            "role": S.role,
            "is_leader": S.is_leader,
            "tui_started": tui_started,
            "available_teams": available_teams,
            "hint": "Workspace ready. Use 'claim' to get a task, or 'ready' to see available tasks.",
        }
    )


async def tool_claim(_args: dict) -> str:
    """Claim next ready task (highest priority first) with actionable errors.

    If agent has a role set, will prioritize tasks with matching tags.
    Tasks with tags that don't match agent's role are filtered out.
    """
    _get_backend().do_sync()

    r = await bd("ready")

    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "error": r["error"],
                "hint": "Run 'init' first to initialize workspace, or 'doctor' to fix issues.",
            }
        )

    if not r or (isinstance(r, list) and len(r) == 0):
        return j(
            {
                "ok": 0,
                "msg": "no ready tasks",
                "hint": "No tasks available to claim. Use 'add' to create new tasks, or 'ls' to see all issues.",
            }
        )

    issues = r if isinstance(r, list) else [r]

    if S.role:
        matching_issues = []
        for issue in issues:
            tags = _issue_tags(issue)
            if not tags or S.role in [t.lower() for t in tags]:
                matching_issues.append(issue)

        if not matching_issues:
            return j(
                {
                    "ok": 0,
                    "msg": f"no tasks for role '{S.role}'",
                    "hint": f"No tasks with tag '{S.role}' or untagged tasks. Use 'ready' to see all available tasks.",
                    "total_ready": len(issues),
                }
            )
        issues = matching_issues

    issue = issues[0]
    issue_id = issue.get("id", "")

    await bd("update", issue_id, "--status", "in_progress")

    S.issue = issue_id
    S.current_task = issue_id

    registry = get_registry(_state.WS)
    registry.update_task(AGENT, issue_id)

    role_info = f" [{S.role}]" if S.role else ""
    await send_msg(
        f"claimed:{issue_id}", f"{issue.get('title', '')}{role_info}", importance="high"
    )

    return j(
        {
            "id": issue_id,
            "t": issue.get("title", ""),
            "p": issue.get("priority", 2),
            "s": "in_progress",
            "tags": _issue_tags(issue),
            "hint": "Task claimed. Use 'reserve' before editing files, then 'done' when complete.",
        }
    )


async def tool_done(args: dict) -> str:
    """Close task and sync with actionable errors."""
    issue_id = args.get("id", S.issue)
    if not issue_id:
        return j(
            {
                "error": "no issue id",
                "hint": "Provide an issue ID, or use 'claim' first to set current task.",
            }
        )

    msg = args.get("msg", "completed")

    r = await bd("close", issue_id, "--reason", msg)
    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "error": r["error"],
                "hint": f"Failed to close issue '{issue_id}'. Use 'show' to verify issue exists.",
            }
        )

    if S.reserved_files:
        for path in list(S.reserved_files):
            res_file = os.path.join(reservation_dir(), f"{path_hash(path)}.json")
            if os.path.exists(res_file):
                try:
                    os.remove(res_file)
                except Exception:
                    pass
        S.reserved_files.clear()

    _get_backend().do_sync()

    await send_msg(f"done:{issue_id}", msg, importance="high")

    S.issue = None
    S.current_task = None
    S.done += 1

    registry = get_registry(_state.WS)
    registry.update_task(AGENT, None)

    return j(
        {
            "ok": 1,
            "done": S.done,
            "hint": "Task completed. Restart session for best performance (1 task = 1 session pattern).",
        }
    )
