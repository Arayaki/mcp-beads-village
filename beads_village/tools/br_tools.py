"""Extra br tools: search, stale, changelog, graph, defer, undefer."""

from .. import safety
from ..cli_backend import BeadsBackend, missing_hint, require_br
from ..helpers import j


def _get_backend() -> BeadsBackend:
    """The shared backend: current workspace, and `--actor` = this agent."""
    from .lifecycle import _get_backend as shared

    return shared()


def _require_br() -> str | None:
    """Return error JSON if br is missing, else None."""
    try:
        require_br()
    except FileNotFoundError:
        return j({"error": "br CLI not found", "hint": missing_hint()})
    return None


async def tool_search(args: dict) -> str:
    """Full-text search issues. Requires br backend."""
    err = _require_br()
    if err:
        return err

    query = safety.opt_str(args, "query", "", max=1000).strip()
    if not query:
        return j({"error": "query required"})

    safety.argv_arg(query, "query")  # a leading '-' would be read as a flag
    backend = _get_backend()
    cmd_args = ["search", query]

    status = safety.opt_str(args, "status", max=64)
    if status:
        cmd_args.extend(["--status", status])

    label = safety.opt_str(args, "label", max=64)
    if label:
        cmd_args.extend(["--label", label])

    limit = safety.opt_int(args, "limit", 0, 1000)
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

    days = safety.opt_int(args, "days", 0, 3650)
    if days:
        cmd_args.extend(["--days", str(days)])

    status = safety.opt_str(args, "status", max=64)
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

    since = safety.opt_str(args, "since", max=64)
    if since:
        cmd_args.extend(["--since", since])

    since_tag = safety.opt_str(args, "since_tag", max=128)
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

    issue = safety.opt_str(args, "issue", max=64)
    if issue:
        cmd_args.append(safety.validate_issue_id(issue))

    if safety.opt_bool(args, "compact"):
        cmd_args.append("--compact")

    if safety.opt_bool(args, "all"):
        cmd_args.append("--all")

    return j(backend.run(*cmd_args))


async def tool_defer(args: dict) -> str:
    """Defer issues (schedule for later). Requires br backend."""
    err = _require_br()
    if err:
        return err

    if not args.get("ids"):
        return j({"error": "ids required (list of issue IDs)"})
    ids = safety.argv_ids(args["ids"])

    backend = _get_backend()
    cmd_args = ["defer", *ids]

    until = safety.opt_str(args, "until", max=64)
    if until:
        cmd_args.extend(["--until", until])

    return j(backend.run(*cmd_args))


async def tool_undefer(args: dict) -> str:
    """Undefer issues (make ready again). Requires br backend."""
    err = _require_br()
    if err:
        return err

    if not args.get("ids"):
        return j({"error": "ids required (list of issue IDs)"})
    ids = safety.argv_ids(args["ids"])

    backend = _get_backend()
    return j(backend.run("undefer", *ids))
