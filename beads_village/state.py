import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Set, List


AGENT = os.environ.get("BEADS_AGENT", f"agent-{os.getpid()}")

WS = os.environ.get("BEADS_WS", os.getcwd())

TEAM = os.environ.get("BEADS_TEAM", "default")

BEADS_VILLAGE_BASE = os.environ.get(
    "BEADS_VILLAGE_BASE", os.path.join(os.path.expanduser("~"), ".beads-village")
)


@dataclass
class State:
    """Agent session state."""

    issue: Optional[str] = None
    start: datetime = field(default_factory=datetime.now)
    done: int = 0
    reserved_files: Set[str] = field(default_factory=set)
    role: Optional[str] = None
    is_leader: bool = False
    team: str = "default"
    current_task: Optional[str] = None


S = State()


def _get_team_mail_dir(team: str = None):
    """Get mail directory for a team."""
    t = team or TEAM
    return os.path.join(BEADS_VILLAGE_BASE, t, "mail")


def _get_team_registry_dir(team: str = None):
    """Get agent registry directory for a team."""
    t = team or TEAM
    return os.path.join(BEADS_VILLAGE_BASE, t, "agents")


def get_available_teams() -> List[str]:
    """List all available teams (directories in ~/.beads-village/)."""
    teams = []
    if os.path.isdir(BEADS_VILLAGE_BASE):
        for name in os.listdir(BEADS_VILLAGE_BASE):
            team_dir = os.path.join(BEADS_VILLAGE_BASE, name)
            if os.path.isdir(team_dir):
                teams.append(name)
    return sorted(teams)


def global_mail_dir() -> str:
    """Global mail directory - shared across ALL workspaces IN CURRENT TEAM.

    Messages sent here are visible to agents in any workspace within the team.
    Used for cross-workspace coordination.
    """
    d = _get_team_mail_dir(TEAM)
    os.makedirs(d, exist_ok=True)
    return d


def agent_registry_dir() -> str:
    """Agent registry directory - tracks active agents IN CURRENT TEAM.

    Each agent registers with: agent_id, workspace, capabilities, last_seen.
    """
    d = _get_team_registry_dir(TEAM)
    os.makedirs(d, exist_ok=True)
    return d


def mail_dir() -> str:
    """Mail directory - in current workspace."""
    from .helpers import ensure_dir

    return ensure_dir(WS, ".mail")


def mail_db_path() -> str:
    """Path to workspace SQLite mail database."""
    return os.path.join(mail_dir(), "mail.db")


def global_mail_db_path() -> str:
    """Path to global (team-level) SQLite mail database."""
    return os.path.join(global_mail_dir(), "mail.db")


def reservation_dir() -> str:
    """Reservation directory - in current workspace."""
    from .helpers import ensure_dir

    return ensure_dir(WS, ".reservations")
