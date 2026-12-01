import json
import logging
import os
import re
import subprocess
from datetime import datetime, timedelta
from typing import List

from .. import safety
from .. import state as _state
from ..state import AGENT, S
from ..agent_registry import get_registry, safe_heartbeat
from ..helpers import j
from ..cli_backend import FLUSH_HINT, UNSAFE_HINT, require_br, _json_error_message, _plain, attach_warn, error_hint, trusted_env
from .lifecycle import _get_backend, br
from .reservations import cleanup_expired_reservations, get_active_reservations


def get_active_agents(max_age_minutes: int = 30) -> List[dict]:
    """Get list of active agents across all workspaces.

    Args:
        max_age_minutes: Consider agent inactive if not seen within this time
    """
    agents = []
    # The registry (agent_registry) is the one source: validated per entry, never raises.
    for a in get_registry(_state.WS).get_active_agents(max_age=max_age_minutes * 60):
        capabilities = ["general"] + ([a.role] if a.role else []) + (["leader"] if a.is_leader else [])
        agents.append(
            {
                "agent": a.agent_id,
                "ws": a.workspace,
                "capabilities": capabilities,
                "last_seen": datetime.fromtimestamp(a.last_seen).isoformat(),
            }
        )
    return agents


def discover_workspaces() -> List[dict]:
    """Discover all workspaces from registered agents in the same team.

    Returns unique workspaces with their active agent counts.
    """
    agents = get_active_agents()
    ws_map = {}

    for agent in agents:
        ws = agent.get("ws", "")
        if ws:
            if ws not in ws_map:
                ws_map[ws] = {"ws": ws, "agents": [], "count": 0, "team": _state.TEAM}
            ws_map[ws]["agents"].append(agent.get("agent", "unknown"))
            ws_map[ws]["count"] += 1

    return list(ws_map.values())


DAY = 86400
REPAIR_TIMEOUT = 120.0  # br doctor --repair must not be killed half way


async def _delete_closed(days: int) -> dict:
    """Tombstone closed issues whose `closed_at` is older than `days` (>= 1).

    Only reached with cleanup(issues=true). Soft delete: `br delete` without
    --hard/--force keeps a tombstone and refuses issues that others depend on.
    """
    listed = await br("list", "--status", "closed", "--limit", "1000")
    if not isinstance(listed, list):
        return {"deleted": 0, "error": (listed or {}).get("error", "list failed"), "code": (listed or {}).get("code")}
    cutoff = datetime.now() - timedelta(days=days)
    old = []
    for i in listed:
        ts = safety.parse_ts(i.get("closed_at") or i.get("updated_at")) if isinstance(i, dict) else None
        iid = i.get("id") if isinstance(i, dict) else None
        if ts is not None and ts < cutoff and isinstance(iid, str):
            try:
                old.append(safety.validate_issue_id(iid))
            except safety.SafetyError:
                continue
    deleted, errors, replies = 0, [], []
    for k in range(0, len(old), safety.MAX_IDS):
        chunk = old[k : k + safety.MAX_IDS]
        # Re-read just before deleting: skip anything reopened or claimed since the list.
        fresh = await br("show", *chunk)
        still = {
            i.get("id")
            for i in (fresh if isinstance(fresh, list) else [])
            if isinstance(i, dict) and i.get("status") == "closed"
        }
        chunk = [i for i in chunk if i in still]
        if not chunk:
            continue
        r = await br("delete", *chunk, "--reason", f"cleanup: closed > {days}d")
        if isinstance(r, dict) and r.get("error"):
            errors.append(r["error"])
        else:
            deleted += len(chunk)
            replies.append(r)
    out = attach_warn({"deleted": deleted}, *replies)
    if errors:
        out["error"] = errors[0]
    return out


def _prune_mail(days: int) -> dict:
    """Prune mail older than `days` from the workspace and the team mailbox (those that exist; none is created).

    One broken mailbox does not hide the other: its error is reported, the count is of what was deleted."""
    from .. import messaging

    pruned, failed = 0, False
    for path_of in (_state.mail_db_path, _state.global_mail_db_path):
        try:
            path = path_of()
            if os.path.exists(path):
                pruned += messaging.prune_messages(path, days)
        except Exception:
            logging.getLogger(__name__).exception("cleanup: mail prune failed")
            failed = True
    out = {"mail_pruned": pruned}
    if failed:
        out["mail_error"] = "mail prune failed"
    return out


async def tool_cleanup(args: dict) -> str:
    """Housekeeping: old stored tool output, mail and expired file locks.

    Closed issues are deleted only with issues=true (days >= 1). It never
    runs `br doctor --repair`; use doctor(repair=true) for that.
    """
    days = safety.opt_int(args, "days", 0, 3650, 2)
    delete_issues = safety.opt_bool(args, "issues")
    if delete_issues and days < 1:
        return j({"ok": 0, "error": "issues=true needs days >= 1"})

    out = {"ok": 1, "days": days, "context_pruned": 0, "mail_pruned": 0, "locks_expired": 0, "cleaned": 0}
    try:
        from ..context_store import prune

        out["context_pruned"] = prune(older_than=days * DAY)
    except Exception:
        logging.getLogger(__name__).exception("cleanup: context prune failed")
        out["context_error"] = "context prune failed"
    out.update(_prune_mail(days))
    try:
        out["locks_expired"] = cleanup_expired_reservations()
    except Exception:
        logging.getLogger(__name__).exception("cleanup: lock cleanup failed")
        out["locks_error"] = "lock cleanup failed"

    if delete_issues:
        res = await _delete_closed(days)
        out["cleaned"] = res["deleted"]
        if res.get("error"):
            out["ok"] = 0
            out["error"] = res["error"]
            out["hint"] = error_hint(res, "Run 'doctor' to check the workspace.")
        attach_warn(out, res)
    else:
        out["hint"] = "Closed issues are kept. Pass issues=true (days>=1) to delete old ones."
    return j(out)


def _compact_doctor(r: dict) -> dict:
    """Keep only health, repair outcome, and checks that are not ok."""
    report = r.get("report", r) if isinstance(r, dict) else {}
    checks = report.get("checks") or []
    problems = [
        {k: c.get(k) for k in ("name", "status", "message") if c.get(k) is not None}
        for c in checks
        if c.get("status") not in ("ok", "pass")
    ]
    out = {
        "ok": 1 if report.get("workspace_health", "healthy") == "healthy" else 0,
        "health": report.get("workspace_health"),
        "checks": len(checks),
        "problems": problems,
    }
    if isinstance(r, dict):
        if r.get("repaired"):
            out["repaired"] = True
        if r.get("message"):
            out["msg"] = r["message"]
    return out


async def tool_doctor(args: dict) -> str:
    """Check beads health (br doctor). Check-only unless repair=true.

    Returns a short summary; pass verbose=true for br's full report.
    repair=true runs `br doctor --repair` (rebuilds the DB from JSONL) with a
    longer timeout so br is not killed half way.
    """
    repair = safety.opt_bool(args, "repair")
    verbose = safety.opt_bool(args, "verbose")
    r = _get_backend().run(
        "doctor", *(["--repair"] if repair else []),
        timeout=REPAIR_TIMEOUT if repair else 30.0, unwrap=False, report_nonzero=True,
    )
    if isinstance(r, dict) and r.get("error"):
        return j({"ok": 0, "error": r["error"], **({"hint": error_hint(r, "")} if error_hint(r, "") else {})})
    if verbose or (isinstance(r, dict) and "output" in r):
        return j(r)
    out = _compact_doctor(r)
    if out["problems"] and not repair:
        out["hint"] = "Check only. doctor(repair=true) rebuilds the DB from JSONL."
    return j(out)


def _compact_sync(cmd: list, out: str) -> dict:
    """Pick the counts an agent needs from br sync JSON."""
    try:
        d = json.loads(out) if out else {}
    except json.JSONDecodeError:
        return {"out": out[:200]}
    if "--flush-only" in cmd:
        keep = ("exported_issues", "errors")
        return {"step": "flush", **{k: d.get(k) for k in keep if d.get(k)}}
    keep = ("created", "updated", "orphans_removed")
    return {"step": "import", **{k: d.get(k) for k in keep if d.get(k)}}


_WOULD_LOSE = re.compile(r"Export would lose \d+ issue\(s\): ([^\n]+)")


def _rows_only_in_the_jsonl(msg: str) -> list:
    """The ids br says an export would lose (rows the JSONL has and the database lacks, e.g. an id renamed in
    the JSONL), so a person knows which lines of `git diff` to read. Only valid issue ids, at most 20."""
    m = _WOULD_LOSE.search(msg)
    ids = [i.strip() for i in m.group(1).split(",")] if m else []
    out = []
    for i in ids:
        try:
            out.append(safety.validate_issue_id(i))
        except safety.SafetyError:
            continue
    return out[:20]


def _flush_refused(msg: str) -> bool:
    """br refuses an export that would overwrite a JSONL holding rows the database lacks."""
    return bool(re.search(r"(?i)refus\w*\b.*\b(export|flush)", msg))


def _run_sync(backend, cmd: list):
    return subprocess.run(cmd, executable=require_br(backend.working_dir), capture_output=True, timeout=backend.timeout, cwd=backend.working_dir, env=trusted_env(backend.actor, backend.working_dir))


async def tool_sync(args: dict) -> str:
    """Flush DB to JSONL, then import JSONL (br sync). This is the only road a JSONL change takes into
    the database (every br write is sent with --no-auto-import). `accept=[ids]` imports a change that
    the import guard refused, for exactly those ids and exactly the bytes whose `digest` the refusal gave
    (a person reviewed them, P3-4; R19 P3-1). The schema requires the two together; the backend refuses
    accept without the right digest."""
    accept = safety.opt_str_list(args, "accept", 100, 64) or None
    digest = safety.opt_str(args, "digest", None, 64)
    backend = _get_backend()
    results = []
    bad = backend.workspace_error()
    if bad:
        return j({"ok": 0, "results": [{"ok": False, "cmd": "sync", "err": bad}], "hint": UNSAFE_HINT})
    for cmd in backend.sync_cmds():
        if results and not results[-1]["ok"]:
            break  # the flush is meaningless (br refuses it) while the import is refused or failed
        try:
            if "--import-only" in cmd:
                # The import writes issues without passing the br sink, so the owner rule is applied
                # to what it would write first (P3-2). The check and the import share one lock.
                refused, r = backend.run_import(accept, digest)
                if refused:
                    results.append({"ok": False, "cmd": "sync --import-only", "err": refused["error"],
                                    "ids": refused.get("ids", []), **({"digest": refused["digest"]} if refused.get("digest") else {}),
                                    **({"hint": refused["hint"]} if refused.get("hint") else {})})
                    continue
            else:
                r = _run_sync(backend, cmd)
            out = r.stdout.decode().strip() if r.stdout else ""
            err = r.stderr.decode().strip() if r.stderr else ""
            if r.returncode == 0:
                results.append({"ok": True, **_compact_sync(cmd, out)})
            else:
                msg = _json_error_message(out) or err[:200] or f"br exited with code {r.returncode}"  # never blank: a step that failed says so
                step = {"ok": False, "cmd": " ".join(cmd[1:3]), "err": _plain(msg, 400)}
                if "--flush-only" in cmd and _flush_refused(msg):
                    # br's own advice is `--force` or an unguarded import: say what a person does instead (R12 P3-2, P3-5).
                    step["err"], step["hint"] = _plain(msg.split("\nHint:")[0], 400), FLUSH_HINT
                    if _rows_only_in_the_jsonl(msg):
                        step["ids"] = _rows_only_in_the_jsonl(msg)
                results.append(step)
        except Exception as e:
            results.append({"ok": False, "cmd": " ".join(cmd[1:3]), "err": str(e)[:100] or type(e).__name__})
    return j({"ok": 1 if all(x["ok"] for x in results) else 0, "results": results})


async def tool_status(args: dict) -> str:
    """Get village status overview.

    Consolidated tool that includes:
    - Basic workspace status (always)
    - Agent/team discovery (include_agents=true)
    - bv tool availability (include_bv=true)

    Replaces: discover, bv_status (now merged here)
    """
    include_agents = args.get("include_agents", False)
    include_bv = args.get("include_bv", False)

    safe_heartbeat()

    # Only the count is needed: ask br for one row and read the total.
    lst = await br("list", "--status", "open", "--limit", "1", unwrap=False)
    if isinstance(lst, dict) and "total" in lst:
        open_count = lst["total"]
    else:
        open_count = len(lst) if isinstance(lst, list) else 0
    unsafe = isinstance(lst, dict) and lst.get("error") and lst  # a failed read must not look like an empty workspace

    reservations = get_active_reservations()

    mins = (datetime.now() - S.start).total_seconds() / 60

    result = {
        "agent": AGENT,
        "ws": _state.WS,
        "team": _state.TEAM,
        "open": open_count,
        "warn": open_count > 200,
        "current": S.issue,
        "reserved": len(S.reserved_files),
        "local_agents": len(set(r.get("agent", "") for r in reservations)),
        "min": round(mins, 1),
        "done": S.done,
    }
    if unsafe:
        result["error"], result["hint"] = unsafe["error"], error_hint(unsafe, "Run 'doctor' to check the workspace.")

    if include_agents:
        all_agents = get_active_agents()
        workspaces = discover_workspaces()
        result["agents"] = [
            {
                "agent": a.get("agent", ""),
                "ws": a.get("ws", ""),
                "capabilities": a.get("capabilities", []),
                "last_seen": a.get("last_seen", ""),
            }
            for a in all_agents
        ]
        result["workspaces"] = workspaces
        result["team_agents"] = len(all_agents)
        result["total_workspaces"] = len(workspaces)
    else:
        all_agents = get_active_agents()
        workspaces = discover_workspaces()
        result["team_agents"] = len(all_agents)
        result["workspaces"] = len(workspaces)

    if args.get("include_stats"):
        from ..context_store import stats

        result["stats"] = stats()

    if include_bv:
        from .bv_tools import _get_bv

        bv = _get_bv()
        if bv.is_available:
            result["bv"] = {
                "available": True,
                "version": bv.get_version(),
                "path": bv.get_bv_path(),
            }
        else:
            result["bv"] = {
                "available": False,
                "hint": "Install the bv binary separately if you want graph analytics; core Beads Village tools work without it.",
            }

    return j(result)
