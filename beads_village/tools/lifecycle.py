import json
import os
import re
from datetime import datetime
from typing import Optional, List

from .. import safety
from .. import state as _state
from ..cli_backend import INSTALL_HINT
from ..state import AGENT, S, get_available_teams, mail_dir, reservation_dir
from ..helpers import j
from ..agent_registry import get_registry, AgentInfo
from .messaging import send_msg
from .reservations import cleanup_expired_reservations, release_own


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
    This is the ONLY writer of `<team>/agents/<AGENT>.json` in this module (one function,
    atomic and private: 0600, a symlink is replaced, never followed). AGENT is validated
    at startup, so it is a safe file name.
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

    safety.write_atomic(reg_file, json.dumps(registration))

    return registration


def _init_error(message: str, hint: str = "") -> str:
    return j(
        {
            "error": message,
            "hint": hint or "Provide a valid directory path with ws parameter, or ensure current directory exists.",
            "available_teams": get_available_teams(),
        }
    )


async def tool_init(args: dict) -> str:
    """Initialize/join a beads workspace with actionable errors.

    Each workspace (BE/FE/Mobile) has its own isolated:
    - .beads/ (task database)
    - .mail/ (messages between agents in this workspace)
    - .reservations/ (file locks)

    Args:
        ws: Workspace directory to join. Must exist and be inside the startup workspace or
            a root in BEADS_ALLOWED_WS (BEADS_ALLOW_ANY_WS=1 lifts that).
        team: Team/project name to join ([A-Za-z0-9._-], at most 64). Can switch teams at runtime.
        role: Agent role (fe/be/mobile/devops/qa/etc). Used for task filtering.
        leader: Informational flag shown to teammates. It is self-granted, so no check may rely on it.
        start_tui: Deprecated/no-op. Kept for backward compatibility; use village_tui() manually.

    All-or-nothing: WS, TEAM, role and leader change only when every check and every
    step succeeded. Any failure puts them back as they were.
    """
    # 1. Validate everything first. Nothing has changed yet.
    new_ws = _state.WS
    new_team = _state.TEAM
    try:
        if args.get("ws"):
            roots, allow_any = _state.allowed_ws_roots()
            new_ws = safety.resolve_ws(args["ws"], roots, allow_any)
        if args.get("team"):
            new_team = safety.validate_team(args["team"])
    except safety.ArgError as e:
        return _init_error(str(e))
    if not os.path.isdir(new_ws):
        return _init_error(f"workspace not found: {new_ws}")

    # 2. Commit, run the rest, and roll back on any failure.
    before = (_state.WS, _state.TEAM, S.role, S.is_leader, S.team)
    _state.WS, _state.TEAM = new_ws, new_team
    if isinstance(args.get("role"), str) and args["role"]:
        S.role = args["role"].lower().strip()
    if args.get("leader"):
        S.is_leader = bool(args["leader"])
    try:
        result = await _join_workspace()
    except safety.SafetyError as e:
        result = {"error": str(e), "hint": "A directory under the workspace or ~/.beads-village is not safe to use."}
    except BaseException:
        _state.WS, _state.TEAM, S.role, S.is_leader, S.team = before
        raise
    if "error" in result:
        _state.WS, _state.TEAM, S.role, S.is_leader, S.team = before
    return j(result)


async def _join_workspace() -> dict:
    """The part of init that touches disk and br. Returns the reply, or {"error", "hint"}."""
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
            return {"error": err_msg, "hint": INSTALL_HINT}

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

    # Backward-compatible no-op: keep accepting start_tui without auto-launching.
    # Dashboard launch is now manual-only via village_tui().
    return {
        "ok": 1,
        "agent": AGENT,
        "ws": _state.WS,
        "team": _state.TEAM,
        "role": S.role,
        "is_leader": S.is_leader,
        "tui_started": False,
        "available_teams": get_available_teams(),
        "hint": "Workspace ready. Use 'claim' to get a task, or 'ready' to see available tasks.",
    }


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
    """Close task and sync with actionable errors.

    Only the owner closes: the issue is read fresh, `safety.assert_owner` runs on it
    (unassigned issues are open to anyone), and the close carries `--if-unchanged
    <updated_at>` so the issue cannot change between the check and the write.
    `force` skips the acceptance check only, never the ownership check.
    """
    issue_id = args.get("id", S.issue)
    if not issue_id:
        return j(
            {
                "error": "no issue id",
                "hint": "Provide an issue ID, or use 'claim' first to set current task.",
            }
        )
    try:
        issue_id = safety.validate_issue_id(issue_id)
        msg = safety.opt_str(args, "msg", "completed", 50_000)
    except safety.ArgError as e:
        return j({"error": str(e)})

    shown = await br("show", issue_id)
    issue = shown[0] if isinstance(shown, list) and shown else shown
    if isinstance(issue, dict) and issue.get("error"):
        return j(
            {
                "error": issue["error"],
                "hint": f"Failed to read issue '{issue_id}'. Use 'show' to verify issue exists.",
            }
        )
    try:
        safety.assert_owner(issue, AGENT)
    except safety.NotOwner as e:
        return j(
            {
                "ok": 0,
                "error": str(e),
                "hint": "Your id is BEADS_AGENT. If this is your own claim from an earlier session, "
                "start with the same BEADS_AGENT (the default agent-<pid> changes on restart) or use reclaim().",
            }
        )
    token = issue.get("updated_at")
    if not isinstance(token, str) or not token:
        return j({"ok": 0, "error": "cannot verify the issue state (no updated_at)"})

    # Definition of done: refuse while acceptance items are unticked.
    if not args.get("force"):
        from .issues import unchecked_acceptance

        left = unchecked_acceptance(issue)
        if left:
            return j(
                {
                    "ok": 0,
                    "error": "acceptance criteria not met",
                    "ac_left": left,
                    "hint": "Tick items with update(check=...), or done(force=true) to close anyway.",
                }
            )

    r = await br("close", issue_id, "--reason", msg, "--if-unchanged", token)
    if isinstance(r, dict) and r.get("error"):
        changed = r.get("code") == "UPDATE_PRECONDITION_FAILED"
        return j(
            {
                "error": r["error"],
                "hint": "The issue changed after it was read. Run 'show', then call done() again."
                if changed
                else f"Failed to close issue '{issue_id}'. Use 'show' to verify issue exists.",
            }
        )

    locks_left = False
    if S.reserved_files:
        try:
            release_own(list(S.reserved_files))  # our own locks only, exclusive and shared
            S.reserved_files.clear()
        except (safety.SafetyError, OSError):
            locks_left = True  # the issue is closed; the locks expire or release() frees them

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
            "hint": "Task closed, but your file locks could not be released now: call release() later, or let them expire."
            if locks_left
            else "Task completed. Restart session for best performance (1 task = 1 session pattern).",
        }
    )
