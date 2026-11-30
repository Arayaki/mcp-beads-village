"""Stale-claim detection and reclaim, backed by `br coordination`.

br judges a claim using issue age plus two offline snapshots: who holds file
reservations and which agents are alive. We build both snapshots from Beads
Village's own reservations and agent registry, so br sees live evidence.
"""

import json
import os
import tempfile
from datetime import datetime, timezone
from typing import Optional

from .. import state as _state
from ..agent_registry import get_registry
from ..cli_backend import attach_warn, error_hint
from ..helpers import j
from ..state import AGENT, S
from .lifecycle import br
from .messaging import send_msg
from .reservations import get_active_reservations


def _utc_iso(value) -> Optional[str]:
    """Naive-local ISO string or epoch seconds -> UTC ISO string."""
    try:
        if isinstance(value, (int, float)):
            dt = datetime.fromtimestamp(value, tz=timezone.utc)
        else:
            dt = datetime.fromisoformat(str(value))
            if dt.tzinfo is None:
                dt = dt.astimezone()  # treat as local time
        return dt.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OSError):
        return None


def _reservation_snapshot() -> list:
    rows = []
    for r in get_active_reservations():
        expires = _utc_iso(r.get("expires"))
        if not expires:
            continue
        rows.append(
            {
                "holder": r.get("agent", ""),
                "path_pattern": r.get("path", ""),
                "exclusive": r.get("mode", "exclusive") == "exclusive",
                "reason": r.get("reason") or None,
                "expires_ts": expires,
                "thread_id": r.get("reason") or None,
            }
        )
    return rows


def _agent_snapshot() -> list:
    """Liveness evidence for br: agents of ANY team registered in this workspace.

    Only our own private registry counts. The tracked <ws>/.beads-village/agents.json
    is never read here (anyone can edit it), and an unreadable registry gives an
    empty list, never an exception.
    """
    rows = []
    try:
        agents = get_registry(_state.WS).agents_for_workspace(_state.WS)
    except Exception:
        agents = []
    for a in agents:
        last = _utc_iso(a.last_seen) if a.last_seen else None
        if not last:
            continue
        rows.append(
            {
                "name": a.agent_id,
                "task_description": a.current_task or "",
                "last_active_ts": last,
                "contact_policy": "auto",
            }
        )
    return rows


def _write_snapshots(tmpdir: str) -> tuple:
    res_path = os.path.join(tmpdir, "reservations.json")
    agents_path = os.path.join(tmpdir, "agents.json")
    with open(res_path, "w", encoding="utf-8") as f:
        json.dump(_reservation_snapshot(), f)
    with open(agents_path, "w", encoding="utf-8") as f:
        json.dump(_agent_snapshot(), f)
    return res_path, agents_path


def _compact(claim: dict) -> dict:
    issue = claim.get("issue") or {}
    a = claim.get("assessment") or {}
    return {
        "id": issue.get("id", ""),
        "t": issue.get("title", ""),
        "assignee": a.get("assignee"),
        "class": a.get("classification"),
        "age_min": a.get("updated_age_minutes"),
        "reservation": (a.get("reservation") or {}).get("state"),
        "can_reclaim": bool(claim.get("reclaim_allowed_by_policy")),
    }


async def tool_reclaim(args: dict) -> str:
    """List stale claims, or take over one abandoned claim.

    No id: report every in-progress claim with br's verdict.
    With id: transfer that claim to this agent, only if br says it is
    abandoned (old, no live reservation) and nothing changed meanwhile.
    """
    issue_id = (args.get("id") or "").strip()

    with tempfile.TemporaryDirectory(prefix="bv-coord-") as tmp:
        res_path, agents_path = _write_snapshots(tmp)
        snap = ["--reservations", res_path, "--agents", agents_path]
        policy = ["--owner-kind", "swarm-agent"]

        r = await br("coordination", "status", *snap, *policy)
        if isinstance(r, dict) and r.get("error"):
            return j({"error": r["error"], "hint": error_hint(r, "Run 'doctor' to check workspace health.")})

        claims = r.get("claims", []) if isinstance(r, dict) else []

        if not issue_id:
            items = [_compact(c) for c in claims]
            return j(
                {
                    "claims": items,
                    "reclaimable": [i["id"] for i in items if i["can_reclaim"]],
                    "hint": "Call reclaim(id=...) to take over a reclaimable claim.",
                }
            )

        claim = next(
            (c for c in claims if (c.get("issue") or {}).get("id") == issue_id), None
        )
        if claim is None:
            return j({"error": f"no in-progress claim for {issue_id}"})
        if not claim.get("reclaim_allowed_by_policy"):
            return j(
                {
                    "ok": 0,
                    "error": "claim is not reclaimable",
                    "claim": _compact(claim),
                    "hint": "Only stale claims with no live reservation can be reclaimed. Message the owner instead.",
                }
            )

        a = claim.get("assessment") or {}
        previous = a.get("assignee", "")
        r = await br(
            "coordination",
            "reclaim",
            issue_id,
            "--expected-assignee",
            previous,
            "--if-unchanged",
            a.get("updated_at", ""),
            *snap,
            *policy,
        )

    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "ok": 0,
                "error": r["error"],
                "hint": error_hint(r, "The claim changed or became active again. Run reclaim() to refresh."),
            }
        )

    S.issue = issue_id
    S.current_task = issue_id
    get_registry(_state.WS).update_task(AGENT, issue_id)
    await send_msg(
        f"reclaimed:{issue_id}",
        f"{AGENT} took over {issue_id} from {previous} (stale claim)",
        importance="high",
    )

    return j(
        attach_warn(
            {
                "ok": 1,
                "id": issue_id,
                "from": previous,
                "s": "in_progress",
                "hint": "Claim is yours now. Use 'reserve' before editing files.",
            },
            r,
        )
    )
