import hashlib
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Set, List

from . import safety


def _agent_from_env() -> str:
    """The agent id: BEADS_AGENT, or `agent-<pid>`.

    The id is an ownership key (br assignee, lock owner, registry file name,
    message sender), so it is never rewritten: a BEADS_AGENT that does not match
    `safety.AGENT_PATTERN` stops the server at startup with a clear message.
    Silently sanitising it would let two different names collapse into one
    identity and would orphan the claims already stored under the old name.
    """
    raw = os.environ.get("BEADS_AGENT")
    if raw is None or raw == "":
        return f"agent-{os.getpid()}"
    if raw == "all":
        raise SystemExit("beads-village: BEADS_AGENT cannot be 'all' (it is the broadcast address). Pick another id.")
    try:
        return safety.validate_agent(raw)
    except safety.SafetyError:
        raise SystemExit(
            "beads-village: BEADS_AGENT must start with a letter or digit, use only letters, digits "
            f"and . _ @ + - (at most 64 characters), and not contain '..'. Got {raw!r}. "
            "Fix the environment variable; claims made under the old name stay owned by it (see reclaim)."
        ) from None


def _team_from_env() -> str:
    raw = os.environ.get("BEADS_TEAM", "default")
    try:
        return safety.validate_team(raw)
    except safety.SafetyError:
        # A team is only a namespace, so a bad value falls back instead of stopping the server.
        print(f"beads-village: ignoring invalid BEADS_TEAM {raw!r}, using 'default'", file=sys.stderr)
        return "default"


DEFAULT_MAIL_RETENTION_DAYS = 14
MAX_MAIL_RETENTION_DAYS = 3650


def _mail_retention_from_env() -> int:
    """Days to keep mail: BEADS_MAIL_RETENTION_DAYS, an integer 1-3650; 0 turns automatic cleanup off.

    Unset or empty means the default (14). Anything else that is not such an integer ("abc", "-1", "1.5",
    "1e3", "99999") falls back to the default with a warning on stderr, like BEADS_TEAM: a bad value must
    not stop the server, and it must not silently mean "keep forever" or "delete everything".
    """
    raw = os.environ.get("BEADS_MAIL_RETENTION_DAYS")
    if raw is None or raw.strip() == "":
        return DEFAULT_MAIL_RETENTION_DAYS
    text = raw.strip()
    if re.fullmatch(r"[0-9]{1,5}", text) and int(text) <= MAX_MAIL_RETENTION_DAYS:
        return int(text)
    print(
        f"beads-village: ignoring invalid BEADS_MAIL_RETENTION_DAYS {raw[:40]!r} (want an integer 0-{MAX_MAIL_RETENTION_DAYS}), "
        f"using {DEFAULT_MAIL_RETENTION_DAYS}",
        file=sys.stderr,
    )
    return DEFAULT_MAIL_RETENTION_DAYS


AGENT = _agent_from_env()

# The workspace the server was started for. init(ws=) may only move inside it
# (or inside BEADS_ALLOWED_WS); see allowed_ws_roots().
STARTUP_WS = os.path.abspath(os.environ.get("BEADS_WS") or os.getcwd())
WS = STARTUP_WS

TEAM = _team_from_env()

# Mail older than this many days is pruned automatically (0 = never). Read once at start.
MAIL_RETENTION_DAYS = _mail_retention_from_env()

BEADS_VILLAGE_BASE = os.path.abspath(
    os.environ.get("BEADS_VILLAGE_BASE") or os.path.join(os.path.expanduser("~"), ".beads-village")
)


@dataclass
class State:
    """Agent session state."""

    issue: Optional[str] = None
    start: datetime = field(default_factory=datetime.now)
    done: int = 0
    reserved_files: Set[str] = field(default_factory=set)
    role: Optional[str] = None
    # Self-granted by init(leader=true). Informational only: NO security or
    # ownership decision may read it (docs/THREAT-MODEL.md, C-11).
    is_leader: bool = False
    team: str = "default"
    current_task: Optional[str] = None


S = State()


def allowed_ws_roots():
    """(roots, allow_any) that init(ws=) may move into.

    roots = the startup workspace (BEADS_WS, else the start-up cwd) plus every
    path in BEADS_ALLOWED_WS; allow_any = BEADS_ALLOW_ANY_WS=1. The environment
    of a running server does not change, so BEADS_WS is read here as it was at start.
    """
    startup = os.environ.get("BEADS_WS") or STARTUP_WS
    return safety.ws_roots(os.path.abspath(startup), os.environ)


# ---------------------------------------------------------------- team + workspace data dirs
# Every directory below is created with safety.private_dir: 0700, no symlink on
# the way, loose modes tightened on open. Callers get a path they can trust;
# an unsafe directory raises safety.UnsafePath (a SafetyError, shown to the agent).


def _base() -> str:
    """The data base (`~/.beads-village`), private like everything below it.

    A symlink at the base is refused too: point BEADS_VILLAGE_BASE at the real directory instead.
    """
    base = os.path.abspath(BEADS_VILLAGE_BASE)
    parent = os.path.dirname(base)
    if base == parent:
        raise safety.UnsafePath("invalid data directory")
    os.makedirs(parent, exist_ok=True)
    return safety.private_dir(base, under=parent)


def _team_name(team: Optional[str]) -> str:
    return safety.validate_team(team or TEAM)


def _get_team_mail_dir(team: str = None):
    """Path of the mail directory of a team (not created)."""
    return os.path.join(os.path.abspath(BEADS_VILLAGE_BASE), _team_name(team), "mail")


def _get_team_registry_dir(team: str = None):
    """Path of the agent registry directory of a team (not created)."""
    return os.path.join(os.path.abspath(BEADS_VILLAGE_BASE), _team_name(team), "agents")


def team_dir(team: str = None) -> str:
    """`<base>/<team>`, private. The team name is validated, so it cannot leave the base."""
    base = _base()
    return safety.private_dir(os.path.join(base, _team_name(team)), under=base)


def get_available_teams() -> List[str]:
    """Teams that exist: real directories with a valid name (no symlinks, no hidden dirs)."""
    teams = []
    try:
        with os.scandir(os.path.abspath(BEADS_VILLAGE_BASE)) as it:
            for entry in it:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        teams.append(safety.validate_team(entry.name))
                except (safety.SafetyError, OSError):
                    continue
    except OSError:
        pass
    return sorted(teams)


def global_mail_dir() -> str:
    """Global mail directory - shared across ALL workspaces IN CURRENT TEAM.

    Messages sent here are visible to agents in any workspace within the team.
    Used for cross-workspace coordination.
    """
    base = _base()
    return safety.private_dir(_get_team_mail_dir(TEAM), under=base)


def agent_registry_dir() -> str:
    """Agent registry directory - tracks active agents IN CURRENT TEAM.

    Each agent registers with: agent_id, workspace, capabilities, last_seen.
    """
    base = _base()
    return safety.private_dir(_get_team_registry_dir(TEAM), under=base)


def ws_data_dir(ws: Optional[str] = None) -> str:
    """Private per-workspace runtime data (mail.db, context.db), kept OUTSIDE the repo.

    `<base>/.workspaces/<sha256(realpath WS)[:32]>/`. Runtime databases must not
    live in the working tree: a hostile repo could ship one (a pre-made schema
    with triggers) and the server would open it. The leading dot keeps the name
    out of the team namespace (team names cannot start with `.`). `ws` defaults to the current workspace.
    """
    base = _base()
    key = hashlib.sha256(os.path.realpath(ws or WS).encode("utf-8", "surrogatepass")).hexdigest()[:32]
    return safety.private_dir(os.path.join(base, ".workspaces", key), under=base)


def mail_dir() -> str:
    """Mail directory - in current workspace (legacy JSON messages only; the database is in ws_data_dir())."""
    from .helpers import ensure_dir

    return ensure_dir(WS, ".mail")


def mail_db_path() -> str:
    """Path to the workspace SQLite mail database (outside the repo, see ws_data_dir)."""
    return os.path.join(ws_data_dir(), "mail.db")


def global_mail_db_path() -> str:
    """Path to global (team-level) SQLite mail database."""
    return os.path.join(global_mail_dir(), "mail.db")


def reservation_dir() -> str:
    """Reservation directory - in current workspace."""
    from .helpers import ensure_dir

    return ensure_dir(WS, ".reservations")
