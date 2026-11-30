"""find(): search output kept out of context. resume(): small "where was I" block.

resume() follows context-mode's compaction recovery: score every piece of
session state, then greedily keep whole pieces until a 2 KB budget is used.
A piece that does not fit becomes a one-line pointer, never a cut-off text.
It works after a restart too: open claims are found by assignee in br.
"""

from datetime import datetime

from .. import context_store as cs
from .. import state as _state
from ..helpers import j
from ..state import AGENT, S
from .lifecycle import br

STATE_BUDGET = 2048
FIND_BUDGET = cs.OUTPUT_CAP - 800  # bytes of hits per find(): the reply stays under the output cap


async def tool_find(args: dict) -> str:
    """Search stored large outputs (BM25). ref narrows to one output."""
    ref = args.get("ref")
    seq = args.get("seq")
    if ref is not None and seq is not None:
        hit = cs.get_chunk(int(ref), int(seq))
        return j(hit or {"error": f"no chunk {seq} in ref {ref}"})

    query = (args.get("query") or "").strip()
    if not query:
        return j({"error": "query required", "hint": "find(query='...', ref=N)"})
    limit = max(1, min(int(args.get("limit", 5)), 10))
    hits = cs.search(query, ref=int(ref) if ref is not None else None, limit=limit)
    shown, used = [], 0
    for h in hits:
        body = h["body"]
        if cs.blen(body) > cs.SNIPPET_MAX:
            h["body"] = body.encode("utf-8", "replace")[: cs.SNIPPET_MAX].decode("utf-8", "ignore")
            h["more"] = f"find(ref={h['ref']}, seq={h['seq']})"
        cost = cs.blen(h["body"]) + cs.blen(h["title"]) + 80
        if shown and used + cost > FIND_BUDGET:
            continue  # a smaller one may still fit
        shown.append(h)
        used += cost
    out = {"query": query, "hits": shown}
    if len(shown) < len(hits):
        out["cut"] = f"{len(hits) - len(shown)} more hits not shown: narrow the query or pass ref="
    return j(out)


def _issue(r):
    if isinstance(r, list) and r:
        return r[0]
    return r if isinstance(r, dict) and not r.get("error") else None


def _unticked(text: str) -> list:
    return [ln.strip()[5:].strip() for ln in (text or "").splitlines() if ln.strip().startswith("- [ ]")]


async def _pieces() -> list:
    """(weight, key, value, pointer) for each piece of session state."""
    from .messaging import recv_msgs
    from .reservations import get_active_reservations

    pieces = []
    pieces.append((1000, "agent", {"id": AGENT, "ws": _state.WS, "team": _state.TEAM, "role": S.role}, None))

    for e in cs.recent_errors(3):
        pieces.append((900, "error", e, None))

    task_ids = [S.issue] if S.issue else []
    if not task_ids:
        mine = await br("list", "--status", "in_progress", "--assignee", AGENT)
        if isinstance(mine, list):
            task_ids = [i.get("id") for i in mine if i.get("id")][:3]

    for tid in task_ids:
        issue = _issue(await br("show", tid))
        if not issue:
            continue
        pieces.append((800, "task", {"id": tid, "t": issue.get("title"), "s": issue.get("status")}, None))
        left = _unticked(issue.get("acceptance_criteria"))
        if left:
            pieces.append((700, "ac_left", left, f"show(id='{tid}') for acceptance criteria"))
        notes = (issue.get("notes") or "").strip()
        if notes:
            last = notes.splitlines()[-1]
            pieces.append((400, "last_note", last, f"show(id='{tid}') for notes"))
        plan = (issue.get("design") or "").strip()
        if plan:
            pieces.append((300, "plan", plan, f"show(id='{tid}') for the plan"))

    now = datetime.now()
    locks = []
    for r in get_active_reservations():
        if r.get("agent") == AGENT:
            try:
                left_s = int((datetime.fromisoformat(r["expires"]) - now).total_seconds())
            except (KeyError, ValueError):
                left_s = None
            locks.append({"path": r.get("path"), "ttl_s": left_s})
    if locks:
        pieces.append((600, "locks", locks, "reservations() for all locks"))

    try:
        msgs = await recv_msgs(20, True, True, "")
    except Exception:
        msgs = []
    others = [m for m in msgs if m.get("f") != AGENT and m.get("imp") != "low"]
    if others:
        top = [{"f": m.get("f"), "s": m.get("s")} for m in others[-3:]]
        pieces.append((500, "unread", {"count": len(others), "latest": top}, "inbox(unread=true)"))

    return pieces


async def tool_resume(_args: dict) -> str:
    """Where was I? Current task, acceptance left, locks, unread, last errors."""
    pieces = await _pieces()
    pieces.sort(key=lambda p: -p[0])
    out, pointers, used = {}, [], 2  # "{}"
    for _, key, value, pointer in pieces:
        item = j(value)
        cost = len(item.encode()) + len(key) + 4
        if used + cost <= STATE_BUDGET:
            if key in ("error", "task"):
                out.setdefault(key + "s", []).append(value)
            else:
                out[key] = value
            used += cost
        elif pointer:
            pointers.append(pointer)
    if pointers:
        out["more"] = pointers
    if "tasks" not in out:
        out["hint"] = "No open task. claim() to start one."
    return j(out)


def stats_summary() -> dict:
    return cs.stats()


__all__ = ["tool_find", "tool_resume", "stats_summary"]
