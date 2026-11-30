"""
Agent Registry - advisory liveness data for agents across workspaces and teams.

Layout: <base>/<team>/agents/registry/<agent>.json, ONE FILE PER AGENT.

Why one file per agent. Each agent only ever writes its own entry (the file
name is the identity), so two agents can never overwrite each other's data, a
corrupt or forged file costs only that one entry, and there is no shared
read-modify-write to lose updates in. Within one agent the update is still
read-modify-write, so it runs under `safety.file_lock` and lands with
`safety.write_atomic` (0600, in a 0700 directory made by `safety.private_dir`).

Trust. The registry is evidence of liveness, never of ownership (see
docs/THREAT-MODEL.md). Everything read back is parsed per entry
(`safety.load_json_dict`, `parse_ts`, `skip_bad`): a bad entry is skipped, never
fatal; the file name must equal the agent id; `last_seen` cannot be later than
the file's own mtime, so a forged far-future value does not stay "fresh".
The old `<ws>/.beads-village/agents.json` is a tracked repo file. It is read
only by `legacy_agents()` for display, tagged `source="repo"`, and is never
online and never reclaim evidence.

Every mutator is best effort and never raises: liveness data must not break a
tool call (lifecycle.py calls `register`/`update_task` without a try).
"""
import json
import logging
import os
import re
import stat
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import safety
from . import state as _state

_log = logging.getLogger(__name__)

ENTRY_MAX_BYTES = 16 * 1024  # one agent entry is ~300 bytes
LEGACY_MAX_BYTES = 1 << 20
MAX_ENTRIES = 500  # per team directory, bounds the work a hostile directory can cause (newest kept)
STALE_AFTER = 86400  # register() deletes entries nobody has touched for this many seconds
LOCK_TIMEOUT = 0.5  # seconds; a busy lock skips the update instead of stalling the tool call
HEARTBEAT_MIN_INTERVAL = 5.0  # seconds between heartbeat writes per process; online window is 300 s
ONLINE_WINDOW = 300

_ROLE_RE = re.compile(safety.ROLE_PATTERN)  # the one definition, shared with the tool schemas
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _ws_text(path: str) -> str:
    """Workspace path as text JSON can hold: a lone surrogate (non-UTF-8 file
    name) becomes '?'. Use it on BOTH sides of a comparison."""
    return path.encode("utf-8", "replace").decode("utf-8")


def _epoch(value: Any, mtime: Optional[float] = None) -> float:
    """Untrusted time -> epoch seconds, 0.0 when unusable. Never later than now,
    and never later than `mtime` (the moment the file was really written)."""
    try:
        dt = safety.parse_ts(value, clamp_future=True)
        if dt is None:
            return 0.0
        e = dt.timestamp()
    except (OverflowError, OSError, ValueError):
        return 0.0
    if mtime is not None:
        e = min(e, mtime)
    return max(e, 0.0)


@dataclass
class AgentInfo:
    """Information about a registered agent"""
    agent_id: str
    team: str
    role: Optional[str]
    workspace: str
    is_leader: bool
    current_task: Optional[str] = None
    last_seen: float = 0.0
    started_at: float = 0.0
    # Where the entry came from: "registry" (our own files) or "repo" (the old
    # tracked agents.json). Never stored, so a file cannot claim to be trusted.
    source: str = "registry"

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("source", None)
        return d

    @classmethod
    def from_dict(cls, data: dict) -> "AgentInfo":
        """Validated copy of an untrusted entry. Raises ValueError/ArgError when
        the identity fields are unusable; cosmetic fields fall back to empty."""
        return _clean_entry(data)

    @property
    def is_online(self) -> bool:
        """Online if seen in the last 5 minutes. Repo-copy entries never are."""
        return self.source == "registry" and 0 <= time.time() - self.last_seen < ONLINE_WINDOW

    @property
    def status(self) -> str:
        """Get agent status: online, working, offline"""
        if not self.is_online:
            return 'offline'
        if self.current_task:
            return 'working'
        return 'online'


def _clean_entry(
    data: Any,
    *,
    agent_id: Optional[str] = None,
    team: Optional[str] = None,
    mtime: Optional[float] = None,
    source: str = "registry",
) -> AgentInfo:
    """Turn one untrusted dict into an AgentInfo, or raise.

    `agent_id` (the file name / key) must equal the id inside; `team` (the
    directory) overrides the stored team. Identity fields are strict; role,
    workspace, leader flag and current task fall back to empty rather than
    dropping the entry.
    """
    if not isinstance(data, dict):
        raise ValueError("entry is not an object")
    aid = safety.validate_agent(data.get("agent_id"))
    if aid == "all":  # "all" means broadcast in messaging
        raise ValueError("reserved agent id")
    if agent_id is not None and aid != agent_id:
        raise ValueError("agent id does not match its key")
    t = safety.validate_team(data.get("team") if team is None else team)

    role = data.get("role")
    if not (isinstance(role, str) and _ROLE_RE.fullmatch(role)):
        role = None
    ws = data.get("workspace")
    if isinstance(ws, str) and len(ws) <= 4096 and not _CONTROL.search(ws):
        ws = _ws_text(ws)
    else:
        ws = ""
    task = data.get("current_task")
    try:
        task = safety.validate_issue_id(task) if task else None
    except safety.SafetyError:
        task = None
    return AgentInfo(
        agent_id=aid,
        team=t,
        role=role,
        workspace=ws,
        # a tracked repo file can name anyone a leader: only our own files count
        is_leader=data.get("is_leader") is True and source == "registry",
        current_task=task,
        last_seen=_epoch(data.get("last_seen"), mtime),
        started_at=_epoch(data.get("started_at"), mtime),
        source=source,
    )


def _best_effort(default):
    """Run a registry operation; log and return `default` on any failure."""
    def deco(fn):
        def run(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:  # advisory data: never break the caller
                _log.warning("agent registry: %s failed (%s)", fn.__name__, type(exc).__name__)
                return default
        run.__name__ = fn.__name__
        run.__doc__ = fn.__doc__
        return run
    return deco


class AgentRegistry:
    """Registry for tracking active agents (see the module docstring)."""

    def __init__(self, base_path: str = None, team: str = None):
        # base_path is the workspace: it only locates the old repo copy.
        if base_path is None:
            base_path = os.getcwd()
        self.base_path = Path(base_path)
        self._team = team  # None = follow state.TEAM (init(team=) can switch it)
        self.legacy_file = self.base_path / '.beads-village' / 'agents.json'
        self._beat_at: Dict[str, float] = {}

    @property
    def team(self) -> str:
        return self._team or _state.TEAM

    # ------------------------------------------------------------ storage

    def _dir(self, team: Optional[str] = None, create: bool = False) -> str:
        t = safety.validate_team(team or self.team)
        d = os.path.join(_state._get_team_registry_dir(t), "registry")
        if create:
            # team_dir: private base and team dir, validated name (L1); then agents/registry.
            safety.private_dir(d, under=_state.team_dir(t))
        return d

    @staticmethod
    def _path(d: str, agent_id: str) -> str:
        return os.path.join(d, safety.validate_agent(agent_id) + ".json")

    @staticmethod
    def _real_dir(d: str) -> bool:
        try:
            return stat.S_ISDIR(os.lstat(d).st_mode)
        except OSError:
            return False

    def _lock(self, d: str):
        return safety.file_lock(os.path.join(d, ".lock"), LOCK_TIMEOUT)

    def _read(self, d: str, agent_id: str, team: str) -> Optional[AgentInfo]:
        p = self._path(d, agent_id)
        data = safety.load_json_dict(p, ENTRY_MAX_BYTES)
        if data is None:
            return None
        try:
            return _clean_entry(data, agent_id=agent_id, team=team, mtime=os.lstat(p).st_mtime)
        except (ValueError, OSError, safety.SafetyError):
            return None

    def _read_dir(self, team: str) -> List[AgentInfo]:
        """Every valid entry of one team, bad ones skipped."""
        d = self._dir(team)
        if not self._real_dir(d):
            return []
        return safety.skip_bad(
            [n for _, n in self._newest(d)[:MAX_ENTRIES]], lambda n: self._read(d, n, team)
        )

    @staticmethod
    def _newest(d: str) -> List[tuple]:
        """(mtime, agent id) of every entry file, newest first. Newest first so
        a directory over MAX_ENTRIES drops the oldest entries, never a live one."""
        found = []
        with os.scandir(d) as it:
            for e in it:
                if e.name.endswith(".json") and not e.name.startswith("."):
                    try:
                        if e.is_file(follow_symlinks=False):
                            found.append((e.stat(follow_symlinks=False).st_mtime, e.name[:-5]))
                    except OSError:
                        continue
        found.sort(reverse=True)
        return found

    def _team_names(self) -> List[str]:
        out = []
        try:
            with os.scandir(_state.BEADS_VILLAGE_BASE) as it:
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            out.append(safety.validate_team(e.name))
                    except safety.SafetyError:
                        continue
        except OSError:
            pass
        return sorted(out)[:MAX_ENTRIES]

    # ------------------------------------------------------------ writes

    @_best_effort(False)
    def register(self, agent: AgentInfo) -> bool:
        """Register or update an agent. Returns False (never raises) on failure."""
        now = time.time()
        info = _clean_entry(agent.to_dict(), source="registry")
        info.last_seen = now
        info.started_at = now
        d = self._dir(info.team, create=True)
        with self._lock(d):
            self._prune(d, keep=info.agent_id, now=now)
            safety.write_atomic(self._path(d, info.agent_id), json.dumps(info.to_dict()))
        self._beat_at[info.agent_id] = now
        return True

    def _prune(self, d: str, keep: str, now: float) -> None:
        """Delete entries not touched for STALE_AFTER seconds (default agent ids
        are per process, so files would pile up forever). Caller holds the lock."""
        for mtime, name in self._newest(d):
            if name != keep and now - mtime > STALE_AFTER:
                try:
                    os.unlink(os.path.join(d, name + ".json"))
                except OSError:
                    pass

    def _update(self, agent_id: str, **changes) -> bool:
        """Read-modify-write of ONE existing entry under the lock."""
        d = self._dir(create=True)
        with self._lock(d):
            cur = self._read(d, agent_id, self.team)
            if cur is None:
                return False
            for k, v in changes.items():
                setattr(cur, k, v)
            cur.last_seen = time.time()
            safety.write_atomic(self._path(d, agent_id), json.dumps(cur.to_dict()))
        self._beat_at[agent_id] = cur.last_seen
        return True

    @_best_effort(False)
    def heartbeat(self, agent_id: str) -> bool:
        """Update the agent's last_seen. False when it is not registered.
        Writes at most once per HEARTBEAT_MIN_INTERVAL per process."""
        last = self._beat_at.get(agent_id)
        if last is not None and 0 <= time.time() - last < HEARTBEAT_MIN_INTERVAL:
            return True
        return self._update(agent_id)

    @_best_effort(False)
    def update_task(self, agent_id: str, task_id: Optional[str]) -> bool:
        """Update agent's current task (None clears it)."""
        task = safety.validate_issue_id(task_id) if task_id else None
        return self._update(agent_id, current_task=task)

    @_best_effort(False)
    def unregister(self, agent_id: str) -> bool:
        """Remove agent from registry"""
        d = self._dir(create=True)
        with self._lock(d):
            if self._read(d, agent_id, self.team) is None:
                return False
            os.unlink(self._path(d, agent_id))
        self._beat_at.pop(agent_id, None)
        return True

    @_best_effort(0)
    def cleanup_stale(self, max_age: int = 3600) -> int:
        """Remove agents not seen for max_age seconds (default 1 hour)"""
        now = time.time()
        d = self._dir(create=True)
        removed = 0
        with self._lock(d):
            for a in self._read_dir(self.team):
                if now - a.last_seen > max_age:
                    os.unlink(self._path(d, a.agent_id))
                    removed += 1
        return removed

    # ------------------------------------------------------------ reads

    @_best_effort(None)
    def get_agent(self, agent_id: str) -> Optional[AgentInfo]:
        """Get a specific agent of the current team"""
        return self._read(self._dir(), agent_id, self.team)

    @_best_effort([])
    def get_all_agents(self) -> List[AgentInfo]:
        """All valid entries of the current team"""
        return self._read_dir(self.team)

    def get_active_agents(self, max_age: int = 300) -> List[AgentInfo]:
        """Agents of the current team seen within max_age seconds"""
        now = time.time()
        return [a for a in self.get_all_agents() if 0 <= now - a.last_seen < max_age]

    @_best_effort([])
    def get_team_agents(self, team: str, active_only: bool = True) -> List[AgentInfo]:
        """Agents of a specific team"""
        agents = self._read_dir(team)
        if active_only:
            agents = [a for a in agents if a.is_online]
        return agents

    @_best_effort([])
    def get_teams(self) -> List[str]:
        """Teams that have an agent seen in the last 5 minutes"""
        return [t for t in self._team_names() if self.get_team_agents(t)]

    @_best_effort([])
    def all_agents(self) -> List[AgentInfo]:
        """Every valid entry of every team (for the dashboard)."""
        out: List[AgentInfo] = []
        for t in self._team_names():
            out.extend(self._read_dir(t))
        return out

    @_best_effort([])
    def agents_for_workspace(self, workspace: str) -> List[AgentInfo]:
        """Entries of ANY team that registered in `workspace`: the liveness
        evidence for reclaim (a claim in this workspace's br database can be
        held by an agent of another team)."""
        want = _ws_text(os.path.realpath(workspace))
        return [a for a in self.all_agents()
                if a.workspace and _ws_text(os.path.realpath(a.workspace)) == want]

    @_best_effort([])
    def legacy_agents(self) -> List[AgentInfo]:
        """Entries of the old <ws>/.beads-village/agents.json. DISPLAY ONLY:
        a tracked repo file anyone can edit. Offline, `source="repo"`."""
        p = str(self.legacy_file)
        data = safety.load_json_dict(p, LEGACY_MAX_BYTES)
        if data is None:
            return []
        try:
            mtime = os.lstat(p).st_mtime
        except OSError:
            mtime = None
        pairs = list(data.items())[:MAX_ENTRIES]
        return safety.skip_bad(
            pairs, lambda kv: _clean_entry(kv[1], agent_id=kv[0], mtime=mtime, source="repo")
        )

    def get_stats(self) -> dict:
        """Get registry statistics (current team)"""
        all_agents = self.get_all_agents()
        active = [a for a in all_agents if a.is_online]
        working = [a for a in active if a.current_task]
        teams = set(a.team for a in active)

        return {
            'total_registered': len(all_agents),
            'active': len(active),
            'working': len(working),
            'idle': len(active) - len(working),
            'offline': len(all_agents) - len(active),
            'teams': list(teams),
            'team_count': len(teams)
        }


# Singleton instance
_registry: Optional[AgentRegistry] = None

def get_registry(base_path: str = None) -> AgentRegistry:
    """Get or create the agent registry singleton"""
    global _registry
    if _registry is None or (base_path and str(_registry.base_path) != base_path):
        _registry = AgentRegistry(base_path)
    return _registry


def safe_heartbeat(agent_id: Optional[str] = None) -> bool:
    """Mark this agent alive. Never raises, whatever state the registry is in.
    False when the agent is not registered yet or the write failed."""
    try:
        return bool(get_registry(_state.WS).heartbeat(agent_id or _state.AGENT))
    except Exception:
        return False
