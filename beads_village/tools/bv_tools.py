import os
import sys

from .. import safety
from .. import state as _state
from ..helpers import j
from ..bv_manager import get_bv_manager, BvManager, launch_terminal
from ..cli_backend import UNSAFE_HINT, BeadsBackend


def _get_workspace() -> str:
    """Get current workspace path"""
    return _state.WS


def _get_bv() -> BvManager:
    """Get BvManager for current workspace"""
    return get_bv_manager(str(_get_workspace()))


async def tool_bv_insights(_args: dict) -> str:
    """Graph analysis: bottlenecks, keystones, cycles, PageRank, Betweenness.

    Returns pre-computed graph metrics for AI decision making.
    Requires bv binary (install: go install github.com/Dicklesworthstone/beads_viewer/cmd/bv@latest)
    """
    bv = _get_bv()
    if not bv.is_available:
        return j({"error": "bv not available", "hint": "Install bv for graph analysis"})
    return j(bv.get_insights())


async def tool_bv_plan(_args: dict) -> str:
    """Parallel execution plan with tracks.

    Returns issue tracks that can be worked on in parallel.
    Uses Union-Find algorithm to detect independent work streams.
    """
    bv = _get_bv()
    if not bv.is_available:
        return j(
            {"error": "bv not available", "hint": "Install bv for execution planning"}
        )
    return j(bv.get_plan())


async def tool_bv_priority(args: dict) -> str:
    """Priority recommendations based on graph analysis.

    Ranks issues by impact score combining:
    - PageRank (30%): Recursive importance
    - Betweenness (30%): Bottleneck detection
    - BlockerRatio (20%): How many issues unblocked
    - Staleness (10%): Time since last update
    - Priority (10%): Manual priority setting

    Args:
        limit: Max issues to return (default 5)
    """
    limit = safety.opt_int(args, "limit", 1, 100, 5)
    bv = _get_bv()
    if not bv.is_available:
        return j(
            {
                "error": "bv not available",
                "hint": "Install bv for priority recommendations",
            }
        )
    return j(bv.get_priority(limit))


async def tool_bv_diff(args: dict) -> str:
    """Compare issue changes between git revisions.

    Args:
        since: Start revision (commit SHA, tag, branch, or date like '3 days ago')
        as_of: End revision (default: current state)

    Examples:
        bv_diff(since='HEAD~5')  # Changes in last 5 commits
        bv_diff(since='v1.0.0')  # Changes since tag
        bv_diff(since='3 days ago')  # Changes in last 3 days
    """
    since = safety.opt_str(args, "since", max=256)
    as_of = safety.opt_str(args, "as_of", max=256)
    bv = _get_bv()
    if not bv.is_available:
        return j({"error": "bv not available", "hint": "Install bv for diff analysis"})
    return j(bv.get_diff(since, as_of))


async def tool_bv_tui(args: dict) -> str:
    """Launch Beads Viewer TUI dashboard in new terminal.

    Opens interactive TUI for human operators to view:
    - Kanban board (Open/In Progress/Blocked/Closed)
    - Dependency graph visualization
    - Insights dashboard (bottlenecks, keystones, cycles)
    - Actionable view (what to work on next)

    Args:
        recipe: Filter preset (default, actionable, recent, blocked, high-impact, stale)
    """
    recipe = safety.opt_str(args, "recipe", max=64)
    bv = _get_bv()
    if not bv.is_available:
        return j({"error": "bv not available", "hint": "Install bv for TUI dashboard"})
    return j(bv.start_tui(recipe))


async def tool_bv_status(_args: dict) -> str:
    """Check bv availability and version.

    Returns bv binary status and version info.
    """
    bv = _get_bv()
    if not bv.is_available:
        return j(
            {
                "available": False,
                "hint": "Install bv: go install github.com/Dicklesworthstone/beads_viewer/cmd/bv@latest",
            }
        )
    return j({"available": True, "version": bv.get_version(), "path": bv.get_bv_path()})


async def tool_village_tui(args: dict) -> str:
    """Launch Beads Village Dashboard TUI.

    Shows:
    - Teams and agents online
    - Tasks board (Kanban view)
    - File locks and messages
    - Real-time updates
    """
    try:
        import textual  # noqa: F401
    except ImportError:
        return j(
            {
                "error": "textual not installed",
                "hint": "Install with: pip install textual",
            }
        )

    bad = BeadsBackend(_state.WS).workspace_error()
    if bad:
        return j({"error": bad, "code": "UNSAFE_WORKSPACE", "hint": UNSAFE_HINT})

    # argv list, never a shell string: the workspace path is data (see
    # bv_manager.launch_terminal).
    # `python -m` puts the current directory first on sys.path, so it must not
    # be the workspace (a repo could ship its own beads_village package): run
    # from the directory this package was loaded from.
    argv = [sys.executable, "-m", "beads_village.dashboard", _state.WS]
    home = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        if not launch_terminal(argv, home):
            return j(
                {
                    "error": "No terminal emulator found",
                    "hint": "Install gnome-terminal, xterm, konsole, xfce4-terminal, alacritty, or kitty",
                }
            )
        return j({"ok": 1, "message": "Village Dashboard launched in new terminal"})
    except safety.SafetyError:
        raise
    except Exception as e:
        return j({"error": str(e), "hint": "Failed to launch dashboard"})
