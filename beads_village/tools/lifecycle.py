import json
import os
import re
from datetime import datetime
from typing import Optional, List

from .. import state as _state
from ..cli_backend import INSTALL_HINT
from ..state import AGENT, S, get_available_teams, mail_dir, reservation_dir
from ..helpers import j, path_hash
from ..agent_registry import get_registry, AgentInfo
from .messaging import send_msg
from .reservations import cleanup_expired_reservations


_backend = None

# Matches only a real "workspace already set up" error (br's
# ALREADY_INITIALIZED code). A loose "already"
# check also matched unrelated failures like "recovery already failed".
_ALREADY_INIT_RE = re.compile(r"already[ _]initiali[sz]ed", re.IGNORECASE)


def _issue_tags(issue: dict) -> List[str]:
    """Role tags of an issue. br returns them as "labels"."""
    return issue.get("labels") or issue.get("tags") or []


def _get_backend():
    from ..cli_backend import BeadsBackend

    global _backend
    if _backend is None or _backend.working_dir != _state.WS:
        _backend = BeadsBackend(working_dir=_state.WS, actor=AGENT)
    return _backend


async def br(*args, timeout: float = 30.0, unwrap: bool = True) -> dict:
    """Run a br command in the current workspace."""
    return _get_backend().run(*args, timeout=timeout, unwrap=unwrap)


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
    if not os.path.isdir(local_beads):
        # br auto-discovers .beads/ in parent dirs (e.g. ~/.beads). Pin the
        # database to this workspace so we never write into an ancestor's DB.
        init_args += ["--db", os.path.join(local_beads, "beads.db")]

    result = await br(*init_args)
    if result.get("error"):
        err_msg = str(result.get("error", ""))
        if not _ALREADY_INIT_RE.search(err_msg):
            return j(
                {
                    "error": err_msg,
                    "hint": INSTALL_HINT,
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


# How many ranked candidates claim() tries before giving up on races.
_MAX_CLAIM_ATTEMPTS = 5


def _role_ok(issue: dict) -> bool:
    """True if the issue is untagged or tagged with this agent's role."""
    if not S.role:
        return True
    tags = _issue_tags(issue)
    return not tags or S.role in [t.lower() for t in tags]


async def _ranked_ready() -> list:
    """Ready, unclaimed issues, best first.

    Uses `br scheduler` (priority + dependency impact + stale-claim evidence).
    Falls back to `br ready --unassigned` if the scheduler is unavailable.
    """
    r = await br("scheduler")
    if isinstance(r, dict) and isinstance(r.get("recommendations"), list):
        out = []
        for rec in r["recommendations"]:
            issue = dict(rec.get("issue") or {})
            if issue.get("assignee"):
                continue
            issue["_score"] = rec.get("score")
            out.append(issue)
        return out
    r = await br("ready", "--unassigned")
    if isinstance(r, dict) and r.get("error"):
        return r
    return r if isinstance(r, list) else []


async def tool_claim(_args: dict) -> str:
    """Atomically claim the best ready task for this agent.

    Ranking comes from `br scheduler`. Each candidate is taken with
    `br update --claim` (assignee + in_progress in one transaction), so two
    agents can never own the same task. A lost race moves on to the next one.
    """
    issues = await _ranked_ready()

    if isinstance(issues, dict):
        return j(
            {
                "error": issues["error"],
                "hint": "Run 'init' first to initialize workspace, or 'doctor' to fix issues.",
            }
        )

    if not issues:
        return j(
            {
                "ok": 0,
                "msg": "no ready tasks",
                "hint": "No tasks available to claim. Use 'add' to create new tasks, or 'ls' to see all issues.",
            }
        )

    matching = [i for i in issues if _role_ok(i)]
    if not matching:
        return j(
            {
                "ok": 0,
                "msg": f"no tasks for role '{S.role}'",
                "hint": f"No tasks with tag '{S.role}' or untagged tasks. Use 'ls' with status='ready' to see all.",
                "total_ready": len(issues),
            }
        )

    issue = None
    lost = []
    for cand in matching[:_MAX_CLAIM_ATTEMPTS]:
        r = await br("update", cand.get("id", ""), "--claim")
        if isinstance(r, dict) and r.get("error"):
            if r.get("code") == "CLAIM_CONFLICT":
                lost.append(cand.get("id", ""))
                continue
            return j(
                {
                    "error": r["error"],
                    "hint": "Claim failed. Run 'doctor' to check workspace health.",
                }
            )
        issue = cand
        break

    if issue is None:
        return j(
            {
                "ok": 0,
                "msg": "all candidates were claimed by other agents",
                "lost": lost,
                "hint": "Call 'claim' again.",
            }
        )

    issue_id = issue.get("id", "")
    S.issue = issue_id
    S.current_task = issue_id

    registry = get_registry(_state.WS)
    registry.update_task(AGENT, issue_id)

    role_info = f" [{S.role}]" if S.role else ""
    await send_msg(
        f"claimed:{issue_id}", f"{issue.get('title', '')}{role_info}", importance="high"
    )

    out = {
        "id": issue_id,
        "t": issue.get("title", ""),
        "p": issue.get("priority", 2),
        "s": "in_progress",
        "tags": _issue_tags(issue),
        "hint": "Task claimed. Use 'reserve' before editing files, then 'done' when complete.",
    }
    if issue.get("_score") is not None:
        out["score"] = issue["_score"]
    return j(out)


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

    # Definition of done: refuse while acceptance items are unticked.
    if not args.get("force"):
        from .issues import unchecked_acceptance

        shown = await br("show", issue_id)
        issue = shown[0] if isinstance(shown, list) and shown else shown
        left = unchecked_acceptance(issue) if isinstance(issue, dict) else []
        if left:
            return j(
                {
                    "ok": 0,
                    "error": "acceptance criteria not met",
                    "ac_left": left,
                    "hint": "Tick items with update(check=...), or done(force=true) to close anyway.",
                }
            )

    r = await br("close", issue_id, "--reason", msg)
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
