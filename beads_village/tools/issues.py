from typing import Any

from .. import safety
from ..cli_backend import attach_warn, error_hint
from ..state import S
from ..helpers import j
from . import lifecycle
from .lifecycle import br
from .messaging import send_msg


def _list_arg(args: dict, key: str, max_len: int) -> list:
    """Optional list of strings; a bare string means one item (documented compat)."""
    v = args.get(key)
    if isinstance(v, str):
        v = [v]
    return safety.opt_str_list({key: v}, key, 50, max_len)


async def tool_add(args: dict) -> str:
    """Create new issue (file issues for anything >2 min) with actionable errors.

    IMPORTANT: Always provide a meaningful description with context about:
    - Why this issue exists (problem statement or need)
    - What needs to be done (scope and approach)
    - How you discovered it (if applicable)

    Use tags to assign tasks to specific roles (fe, be, mobile, devops, qa, etc).
    Agents with matching roles will automatically pick up these tasks.
    """
    title = args.get("title") or ""
    if title:
        # one positional token for br: must not be able to read as a flag
        safety.argv_arg(title, "title", 1000)
    if not title:
        return j(
            {
                "error": "title required",
                "hint": "Provide a clear, actionable title. Example: 'Fix login timeout on slow networks'",
            }
        )

    typ = args.get("typ", "task")
    if not isinstance(typ, str) or typ not in ("task", "bug", "feature", "epic", "chore"):
        return j(
            {
                "error": f"invalid type: {typ}",
                "hint": "Valid types: 'task' (default), 'bug', 'feature', 'epic', 'chore'",
            }
        )

    pri = args.get("pri", 2)
    if isinstance(pri, bool) or not isinstance(pri, int) or pri < 0 or pri > 4:
        return j(
            {
                "error": f"invalid priority: {pri}",
                "hint": "Priority must be 0-4. 0=critical, 1=high, 2=normal (default), 3=low, 4=backlog",
            }
        )

    description = safety.opt_str(args, "desc", "", max=50_000)
    deps = _list_arg(args, "deps", 128)
    parent = args.get("parent", S.issue)
    if parent:
        parent = safety.validate_issue_id(parent)
    tags = [t.lower().strip() for t in _list_arg(args, "tags", 64) if t]
    if any("," in t for t in tags):  # --labels is comma separated
        raise safety.ArgError("tags must not contain ','")

    cmd_args = ["create", title, "-t", typ, "-p", str(pri), "--json"]

    if description:
        cmd_args.extend(["--description", description])

    if tags:
        cmd_args.extend(["--labels", ",".join(tags)])

    ac = _list_arg(args, "ac", 1000)
    if ac:
        checklist = "\n".join(f"- [ ] {item.strip()}" for item in ac if item.strip())
        cmd_args.extend(["--acceptance-criteria", checklist])

    if deps:
        for dep in deps:
            cmd_args.extend(["--deps", dep])

    r = await br(*cmd_args)

    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "error": r["error"],
                "hint": error_hint(r, "Failed to create issue. Run 'init' to initialize workspace first."),
            }
        )

    new_id = r.get("id", "")

    if not new_id:
        return j(
            {
                "error": "failed to create issue",
                "details": r,
                "hint": "Check if workspace is initialized with 'status'",
            }
        )

    link_lost = ""
    linked: Any = None
    if parent and new_id and not deps:
        linked = await br("dep", "add", new_id, parent, "--type", "discovered-from")
        if isinstance(linked, dict) and linked.get("error"):  # e.g. a pull is waiting: SYNC_CONFLICT
            link_lost = f"The link to {parent} was not saved: call sync(), then add the dependency again."

    reply = {
        "id": new_id,
        "t": title,
        "p": pri,
        "typ": typ,
        "tags": tags,
        "desc": description[:100] + "..."
        if len(description) > 100
        else description,
        "parent": parent if not deps and not link_lost else None,
        "deps": deps,
        "hint": f"Issue created. Use 'show {new_id}' to see details.",
    }
    # the export was refused (a pull during the write): the issue is saved
    return j(attach_warn(reply, r, linked, extra=[link_lost]))


async def tool_assign(args: dict) -> str:
    """Assign a task to a specific role or agent (leader only).

    Leaders can use this to explicitly assign tasks to specific roles.
    This adds/updates the tags on the issue.

    Args:
        id: Issue ID to assign
        role: Role to assign to (fe, be, mobile, devops, qa, etc)
        notify: If True, broadcast assignment notification (default: True)
    """
    if not S.is_leader:
        return j(
            {
                "error": "permission denied",
                "hint": "Only leaders can assign tasks. Use init(leader=true) to become a leader.",
            }
        )

    issue_id = args.get("id") or ""
    if not issue_id:
        return j({"error": "id required", "hint": "Provide the issue ID to assign"})
    issue_id = safety.validate_issue_id(issue_id)

    role = args.get("role") or ""
    if not role:
        return j(
            {
                "error": "role required",
                "hint": "Provide a role to assign to (fe, be, mobile, devops, qa, etc)",
            }
        )

    role = safety.check_text(role, "role", 32, 1).lower().strip()
    notify = safety.opt_bool(args, "notify", True)

    issue = await br("show", issue_id)
    if isinstance(issue, dict) and issue.get("error"):
        return j(
            {
                "error": issue["error"],
                "hint": error_hint(issue, f"Issue '{issue_id}' not found. Use 'ls' to see available issues."),
            }
        )

    r = await br("update", issue_id, "--add-label", role)
    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "ok": 0,
                "error": r["error"],
                "hint": error_hint(r, f"Could not label '{issue_id}' with role '{role}'. Nothing was assigned."),
            }
        )

    if notify:
        title = issue.get("title", issue_id) if isinstance(issue, dict) else issue_id
        await send_msg(
            f"assigned:{issue_id}",
            f"Task '{title}' assigned to role: {role}",
            importance="high",
            global_broadcast=True,
        )

    return j(
        attach_warn(
            {
                "ok": 1,
                "id": issue_id,
                "assigned_to": role,
                "hint": f"Task assigned to '{role}'. Agents with this role will see it when they claim().",
            },
            r,
        )
    )


async def tool_ls(args: dict) -> str:
    """List issues with pagination.

    Consolidated tool that supports:
    - status: open|closed|in_progress|ready|all
    - status='ready' returns issues with no blockers (replaces separate 'ready' tool)
    """
    status = safety.opt_str(args, "status", "open", max=32)
    limit = min(safety.opt_int(args, "limit", 1, 1000, 10), 50)
    offset = safety.opt_int(args, "offset", 0, 1_000_000, 0)

    if status == "ready":
        r = await br("ready")

        if isinstance(r, dict) and r.get("error"):
            return j(
                {
                    "error": r["error"],
                    "hint": error_hint(r, "Try running 'sync' to fetch latest state, or 'doctor' to fix issues"),
                }
            )

        if not isinstance(r, list):
            return j(
                {
                    "items": [],
                    "total": 0,
                    "count": 0,
                    "offset": offset,
                    "has_more": False,
                }
            )

        total = len(r)
        paginated = r[offset : offset + limit]

        items = [
            {
                "id": i.get("id", ""),
                "t": i.get("title", ""),
                "p": i.get("priority", 2),
                "s": "ready",
            }
            for i in paginated
        ]

        return j(
            {
                "items": items,
                "total": total,
                "count": len(items),
                "offset": offset,
                "has_more": offset + limit < total,
                "next_offset": offset + limit if offset + limit < total else None,
            }
        )

    # Let br page the list so large backlogs never cross the pipe in full.
    r = await br(
        "list", "--status", status,  # br accepts "all"
        "--limit", str(limit), "--offset", str(offset),
        unwrap=False,
    )

    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "error": r["error"],
                "hint": error_hint(r, "Try running 'doctor' to fix database issues, or 'init' to initialize workspace"),
            }
        )

    if isinstance(r, dict) and isinstance(r.get("issues"), list):
        page = r["issues"]
        total = r.get("total", len(page))
    elif isinstance(r, list):  # older br: full list
        total = len(r)
        page = r[offset : offset + limit]
    else:
        return j(
            {"items": [], "total": 0, "count": 0, "offset": offset, "has_more": False}
        )

    items = [
        {
            "id": i.get("id", ""),
            "t": i.get("title", ""),
            "p": i.get("priority", 2),
            "s": i.get("status", ""),
        }
        for i in page
    ]

    return j(
        {
            "items": items,
            "total": total,
            "count": len(items),
            "offset": offset,
            "has_more": offset + limit < total,
            "next_offset": offset + limit if offset + limit < total else None,
        }
    )


async def tool_show(args: dict) -> str:
    """Get issue details with actionable error messages."""
    issue_id = args.get("id") or ""
    if not issue_id:
        return j(
            {
                "error": "id required",
                "hint": "Provide an issue ID. Use 'ls' or 'ready' to find available issues.",
            }
        )
    issue_id = safety.validate_issue_id(issue_id)

    r = await br("show", issue_id)

    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "error": r["error"],
                "hint": error_hint(r, f"Issue '{issue_id}' not found. Use 'ls' to list available issues."),
            }
        )

    return j(r)


def unchecked_acceptance(issue: dict) -> list:
    """Unticked "- [ ] ..." items in an issue's acceptance criteria."""
    text = issue.get("acceptance_criteria") or ""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("- [ ]"):
            out.append(line[5:].strip())
    return out


async def tool_update(args: dict) -> str:
    """Record plan, progress notes, and acceptance checks on a task.

    plan  -> br design field (write the plan before coding)
    note  -> appended to notes
    check -> tick acceptance items by number ("1,3") or unique text
    ac    -> append new acceptance items
    """
    issue_id = args.get("id") or S.issue
    if not issue_id:
        return j({"error": "no issue id", "hint": "Pass id, or claim() a task first."})
    issue_id = safety.validate_issue_id(issue_id)

    flags = []
    plan = safety.opt_str(args, "plan", max=50_000)
    if plan:
        flags += ["--design", plan]
    note = safety.opt_str(args, "note", max=50_000)
    if note:
        flags += ["--append-notes", note]
    check = args.get("check")
    if check:
        for item in check if isinstance(check, list) else [check]:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise safety.ArgError("check items must be text or numbers")
            flags += ["--check-acceptance", safety.check_text(str(item), "check", 1000)]
    for item in _list_arg(args, "ac", 1000):
        flags += ["--add-acceptance", item]

    if not flags:
        return j({"error": "nothing to update", "hint": "Pass plan, note, check, or ac."})

    # Only the owner may write (C-02): the check, and the --if-unchanged token that ties the
    # write to the issue it checked, are done by BeadsBackend.run for every update.
    r = await br("update", issue_id, *flags)
    if isinstance(r, dict) and r.get("error"):
        if r.get("code") == "NOT_OWNER":
            return j(
                {
                    "error": r["error"],
                    "hint": error_hint(r, "Use reclaim() if the owner is gone. After a restart set BEADS_AGENT to keep your id."),
                }
            )
        return j({"error": r["error"], "hint": error_hint(r, f"Use 'show {issue_id}' to check the task.")})

    shown = await br("show", issue_id)
    issue = shown[0] if isinstance(shown, list) and shown else shown
    left = unchecked_acceptance(issue) if isinstance(issue, dict) else []
    return j(attach_warn({"ok": 1, "id": issue_id, "ac_left": left}, r))
