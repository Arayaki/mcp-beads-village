import json
import os
import subprocess
from datetime import datetime, timedelta
from typing import List

from .. import state as _state
from ..state import AGENT, S, agent_registry_dir
from ..helpers import j
from ..cli_backend import _json_error_message
from .lifecycle import _get_backend, br
from .reservations import get_active_reservations


def update_agent_heartbeat() -> None:
    """Update last_seen timestamp for this agent."""
    reg_file = os.path.join(agent_registry_dir(), f"{AGENT}.json")

    if os.path.exists(reg_file):
        try:
            with open(reg_file, encoding="utf-8") as f:
                reg = json.load(f)
            reg["last_seen"] = datetime.now().isoformat()
            with open(reg_file, "w", encoding="utf-8") as f:
                json.dump(reg, f)
        except (json.JSONDecodeError, OSError):
            pass


def get_active_agents(max_age_minutes: int = 30) -> List[dict]:
    """Get list of active agents across all workspaces.

    Args:
        max_age_minutes: Consider agent inactive if not seen within this time
    """
    agents = []
    cutoff = datetime.now() - timedelta(minutes=max_age_minutes)

    try:
        for fname in os.listdir(agent_registry_dir()):
            if not fname.endswith(".json"):
                continue
            try:
                with open(
                    os.path.join(agent_registry_dir(), fname), encoding="utf-8"
                ) as f:
                    reg = json.load(f)
                last_seen = datetime.fromisoformat(reg.get("last_seen", "2000-01-01"))
                if last_seen > cutoff:
                    agents.append(reg)
            except (json.JSONDecodeError, OSError, ValueError):
                pass
    except OSError:
        pass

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


async def tool_cleanup(args: dict) -> str:
    """Cleanup old closed issues (run every few days)."""
    days = args.get("days", 2)
    try:
        from ..context_store import prune

        prune()  # stored tool output older than 7 days
    except Exception:
        pass
    backend = _get_backend()
    cmd = backend.doctor_cmd()

    try:
        result = subprocess.run(
            cmd, capture_output=True, timeout=backend.timeout, cwd=backend.working_dir
        )
        stdout = result.stdout.decode().strip() if result.stdout else ""
        if result.returncode != 0:
            err = _json_error_message(stdout) or (
                result.stderr.decode()[:200] if result.stderr else ""
            )
            return j({"ok": 0, "error": err or "cleanup failed"})
        try:
            r = json.loads(stdout) if stdout else {}
        except json.JSONDecodeError:
            r = {"output": stdout}
    except Exception as e:
        return j({"ok": 0, "error": str(e)[:100]})

    for sync_cmd in backend.sync_cmds():
        try:
            subprocess.run(
                sync_cmd,
                capture_output=True,
                timeout=backend.timeout,
                cwd=backend.working_dir,
            )
        except Exception:
            pass

    return j({"ok": 1, "days": days, "cleaned": r.get("deleted", r.get("cleaned", 0))})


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
    """Check and fix beads health (br doctor --repair).

    Returns a short summary; pass verbose=true for br's full report.
    """
    backend = _get_backend()
    cmd = backend.doctor_cmd()
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            timeout=backend.timeout,
            cwd=backend.working_dir,
        )
        stdout = result.stdout.decode().strip() if result.stdout else ""
        if result.returncode != 0:
            err = _json_error_message(stdout) or (
                result.stderr.decode()[:200] if result.stderr else ""
            )
            return j({"ok": 0, "error": err or "doctor failed"})
        try:
            r = json.loads(stdout) if stdout else {"ok": 1}
        except json.JSONDecodeError:
            r = {"ok": 1, "output": stdout}
    except Exception as e:
        return j({"ok": 0, "error": str(e)[:100]})
    if args.get("verbose") or "output" in r:
        return j(r)
    return j(_compact_doctor(r))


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


async def tool_sync(_args: dict) -> str:
    """Flush DB to JSONL, then import JSONL (br sync)."""
    backend = _get_backend()
    results = []
    for cmd in backend.sync_cmds():
        try:
            r = subprocess.run(
                cmd,
                capture_output=True,
                timeout=backend.timeout,
                cwd=backend.working_dir,
            )
            out = r.stdout.decode().strip() if r.stdout else ""
            err = r.stderr.decode().strip() if r.stderr else ""
            if r.returncode == 0:
                results.append({"ok": True, **_compact_sync(cmd, out)})
            else:
                msg = _json_error_message(out) or err[:200]
                results.append({"ok": False, "cmd": " ".join(cmd[1:3]), "err": msg})
        except Exception as e:
            results.append({"ok": False, "cmd": " ".join(cmd[1:3]), "err": str(e)[:100]})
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

    update_agent_heartbeat()

    # Only the count is needed: ask br for one row and read the total.
    lst = await br("list", "--status", "open", "--limit", "1", unwrap=False)
    if isinstance(lst, dict) and "total" in lst:
        open_count = lst["total"]
    else:
        open_count = len(lst) if isinstance(lst, list) else 0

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
