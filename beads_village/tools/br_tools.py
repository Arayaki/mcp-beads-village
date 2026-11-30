"""Extra br tools: search, stale, changelog, graph, defer, undefer."""

from ..cli_backend import BeadsBackend, INSTALL_HINT, require_br
from ..helpers import j
from ..state import WS


def _get_backend() -> BeadsBackend:
    return BeadsBackend(working_dir=WS)


def _require_br() -> str | None:
    """Return error JSON if br is missing, else None."""
    try:
        require_br()
    except FileNotFoundError:
        return j({"error": "br CLI not found", "hint": INSTALL_HINT})
    return None


async def tool_search(args: dict) -> str:
    """Full-text search issues. Requires br backend."""
    err = _require_br()
    if err:
        return err

    query = args.get("query", "").strip()
    if not query:
        return j({"error": "query required"})

    backend = _get_backend()
    cmd_args = ["search", query]

    status = args.get("status")
    if status:
        cmd_args.extend(["--status", status])

    label = args.get("label")
    if label:
        cmd_args.extend(["--label", label])

    limit = args.get("limit")
    if limit:
        cmd_args.extend(["--limit", str(limit)])

    return j(backend.run(*cmd_args))


async def tool_stale(args: dict) -> str:
    """Find stale issues not updated in N days. Requires br backend."""
    err = _require_br()
    if err:
        return err

    backend = _get_backend()
    cmd_args = ["stale"]

    days = args.get("days")
    if days:
        cmd_args.extend(["--days", str(days)])

    status = args.get("status")
    if status:
        cmd_args.extend(["--status", status])

    return j(backend.run(*cmd_args))


async def tool_changelog(args: dict) -> str:
    """Generate changelog from closed issues. Requires br backend."""
    err = _require_br()
    if err:
        return err

    backend = _get_backend()
    cmd_args = ["changelog"]

    since = args.get("since")
    if since:
        cmd_args.extend(["--since", since])

    since_tag = args.get("since_tag")
    if since_tag:
        cmd_args.extend(["--since-tag", since_tag])

    return j(backend.run(*cmd_args))


async def tool_graph(args: dict) -> str:
    """Visualize dependency graph. Requires br backend."""
    err = _require_br()
    if err:
        return err

    backend = _get_backend()
    cmd_args = ["graph"]

    issue = args.get("issue")
    if issue:
        cmd_args.append(issue)

    if args.get("compact"):
        cmd_args.append("--compact")

    if args.get("all"):
        cmd_args.append("--all")

    return j(backend.run(*cmd_args))


async def tool_defer(args: dict) -> str:
    """Defer issues (schedule for later). Requires br backend."""
    err = _require_br()
    if err:
        return err

    ids = args.get("ids", [])
    if not ids:
        return j({"error": "ids required (list of issue IDs)"})

    backend = _get_backend()
    cmd_args = ["defer", *ids]

    until = args.get("until")
    if until:
        cmd_args.extend(["--defer", until])

    return j(backend.run(*cmd_args))


async def tool_undefer(args: dict) -> str:
    """Undefer issues (make ready again). Requires br backend."""
    err = _require_br()
    if err:
        return err

    ids = args.get("ids", [])
    if not ids:
        return j({"error": "ids required (list of issue IDs)"})

    backend = _get_backend()
    return j(backend.run("undefer", *ids))
