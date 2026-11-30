from ..state import S
from ..helpers import j
from .lifecycle import br
from .messaging import send_msg


async def tool_add(args: dict) -> str:
    """Create new issue (file issues for anything >2 min) with actionable errors.

    IMPORTANT: Always provide a meaningful description with context about:
    - Why this issue exists (problem statement or need)
    - What needs to be done (scope and approach)
    - How you discovered it (if applicable)

    Use tags to assign tasks to specific roles (fe, be, mobile, devops, qa, etc).
    Agents with matching roles will automatically pick up these tasks.
    """
    title = args.get("title", "")
    if not title:
        return j(
            {
                "error": "title required",
                "hint": "Provide a clear, actionable title. Example: 'Fix login timeout on slow networks'",
            }
        )

    typ = args.get("typ", "task")
    if typ not in ("task", "bug", "feature", "epic", "chore"):
        return j(
            {
                "error": f"invalid type: {typ}",
                "hint": "Valid types: 'task' (default), 'bug', 'feature', 'epic', 'chore'",
            }
        )

    pri = args.get("pri", 2)
    if not isinstance(pri, int) or pri < 0 or pri > 4:
        return j(
            {
                "error": f"invalid priority: {pri}",
                "hint": "Priority must be 0-4. 0=critical, 1=high, 2=normal (default), 3=low, 4=backlog",
            }
        )

    description = args.get("desc", "")
    deps = args.get("deps", [])
    parent = args.get("parent", S.issue)
    tags = args.get("tags", [])

    if isinstance(tags, str):
        tags = [tags]
    tags = [t.lower().strip() for t in tags if t]

    cmd_args = ["create", title, "-t", typ, "-p", str(pri), "--json"]

    if description:
        cmd_args.extend(["--description", description])

    if tags:
        cmd_args.extend(["--labels", ",".join(tags)])

    ac = args.get("ac") or []
    if isinstance(ac, str):
        ac = [ac]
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
                "hint": "Failed to create issue. Run 'init' to initialize workspace first.",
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

    if parent and new_id and not deps:
        await br("dep", "add", new_id, parent, "--type", "discovered-from")

    return j(
        {
            "id": new_id,
            "t": title,
            "p": pri,
            "typ": typ,
            "tags": tags,
            "desc": description[:100] + "..."
            if len(description) > 100
            else description,
            "parent": parent if not deps else None,
            "deps": deps,
            "hint": f"Issue created. Use 'show {new_id}' to see details.",
        }
    )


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

    issue_id = args.get("id", "")
    if not issue_id:
        return j({"error": "id required", "hint": "Provide the issue ID to assign"})

    role = args.get("role", "")
    if not role:
        return j(
            {
                "error": "role required",
                "hint": "Provide a role to assign to (fe, be, mobile, devops, qa, etc)",
            }
        )

    role = role.lower().strip()
    notify = args.get("notify", True)

    issue = await br("show", issue_id)
    if isinstance(issue, dict) and issue.get("error"):
        return j(
            {
                "error": issue["error"],
                "hint": f"Issue '{issue_id}' not found. Use 'ls' to see available issues.",
            }
        )

    r = await br("update", issue_id, "--add-label", role)
    if isinstance(r, dict) and r.get("error"):
        pass

    if notify:
        title = issue.get("title", issue_id) if isinstance(issue, dict) else issue_id
        await send_msg(
            f"assigned:{issue_id}",
            f"Task '{title}' assigned to role: {role}",
            importance="high",
            global_broadcast=True,
        )

    return j(
        {
            "ok": 1,
            "id": issue_id,
            "assigned_to": role,
            "hint": f"Task assigned to '{role}'. Agents with this role will see it when they claim().",
        }
    )


async def tool_ls(args: dict) -> str:
    """List issues with pagination.

    Consolidated tool that supports:
    - status: open|closed|in_progress|ready|all
    - status='ready' returns issues with no blockers (replaces separate 'ready' tool)
    """
    status = args.get("status", "open")
    limit = min(args.get("limit", 10), 50)
    offset = args.get("offset", 0)

    if status == "ready":
        r = await br("ready")

        if isinstance(r, dict) and r.get("error"):
            return j(
                {
                    "error": r["error"],
                    "hint": "Try running 'sync' to fetch latest state, or 'doctor' to fix issues",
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
                "hint": "Try running 'doctor' to fix database issues, or 'init' to initialize workspace",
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
    issue_id = args.get("id", "")
    if not issue_id:
        return j(
            {
                "error": "id required",
                "hint": "Provide an issue ID. Use 'ls' or 'ready' to find available issues.",
            }
        )

    r = await br("show", issue_id)

    if isinstance(r, dict) and r.get("error"):
        return j(
            {
                "error": r["error"],
                "hint": f"Issue '{issue_id}' not found. Use 'ls' to list available issues.",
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

    cmd = ["update", issue_id]
    plan = args.get("plan")
    if plan:
        cmd += ["--design", plan]
    note = args.get("note")
    if note:
        cmd += ["--append-notes", note]
    check = args.get("check")
    if check:
        for item in check if isinstance(check, list) else [check]:
            cmd += ["--check-acceptance", str(item)]
    ac = args.get("ac")
    if ac:
        for item in ac if isinstance(ac, list) else [ac]:
            cmd += ["--add-acceptance", item]

    if len(cmd) == 2:
        return j({"error": "nothing to update", "hint": "Pass plan, note, check, or ac."})

    r = await br(*cmd)
    if isinstance(r, dict) and r.get("error"):
        return j({"error": r["error"], "hint": f"Use 'show {issue_id}' to check the task."})

    shown = await br("show", issue_id)
    issue = shown[0] if isinstance(shown, list) and shown else shown
    left = unchecked_acceptance(issue) if isinstance(issue, dict) else []
    return j({"ok": 1, "id": issue_id, "ac_left": left})
