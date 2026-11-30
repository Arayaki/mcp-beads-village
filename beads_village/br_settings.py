"""Every setting `br` takes from a file a repo controls or from the environment, and what we do about it.

Why this module exists. `br` 0.7.6 does not only do what its argv says. It also reads
`.beads/config.yaml`, `.beads/metadata.json`, `.beads/redirect`, `.beads/routes.jsonl` and `.beads/issues.jsonl`
(all of them files a `git pull` brings in), and about forty environment variables. Four review rounds each found
one more of those that changed which database br used, who an issue belonged to, or whether a JSONL was
imported (`db:`, `redirect`, `no-db`, ...). The fix is the class, not the key:

* ONE table (`SETTINGS`) lists every such input and how it is handled. A test compares it with
  `br config schema`, so a br upgrade that adds a key fails the build until the new key is classified.
* The environment br sees is built, not inherited (`scrub_env`): every `BD_*`, `BR_*`, `BEADS_*` (except
  `BEADS_DIR`, the client's own choice) and `FSQLITE_*` variable is dropped, and the few that can be pinned
  reliably are set to the safe value.
* A repo's `.beads/config.yaml` may only set keys that cannot change the database, the owner, the import or
  flush, the actor, the claim rules or the locks (`ALLOWED_PROJECT_KEYS`). Anything else makes the workspace
  unsafe (`UNSAFE_WORKSPACE`), whatever its spelling or value. This is an allow-list on purpose: br keeps
  several spellings of one key (`no-db`, `no_db`, `no.db`, `sync.auto_import`, `sync.auto.import`, nested
  YAML) and picks between two spellings of the same key by hash order, so an environment pin cannot be trusted
  for those; a key that is not in the file cannot be misread.
* `.beads/routes.jsonl` (a route sends `show`, `update`, `close`, ... for an id prefix to ANOTHER database, past
  `--db`), a `deletions_retention_days` in `metadata.json` and a `backend` other than sqlite are refused too.

Not covered, by design: the user's own `~/.config/beads/config.yaml` and `~/.beads/config.yaml` (same trust as the
environment; the keys br reads reliably from the environment are pinned over them), the DB's own config table, and
a person running `br` by hand.
"""

import os
import re
from typing import Dict, Iterable, List, NamedTuple, Optional, Sequence

PROJECT_CONFIG = "config.yaml"

# The br this table was written against (read from its source and `br config schema`). A test fails when the
# installed br differs, so an upgrade is a review, not a surprise.
REVIEWED_BR_VERSION = "0.7.6"


class Setting(NamedTuple):
    key: str      # canonical name
    source: str   # where br reads it
    effect: str   # what it changes
    safe: str     # the value the village needs
    how: str      # how it is held there
    kind: str     # "config" (a `br config schema` key), "file", "env"


# --- the table -------------------------------------------------------------------------------------------------
# `how` words: ARGV = a flag `_build` adds; ENV = set in `trusted_env`; STRIPPED = removed from the environment;
# REFUSED = `workspace_error` refuses a repo that sets it; ALLOWED = harmless, any value.
_CFG = "`.beads/config.yaml`, user config, `BD_<KEY>`"
SETTINGS = (
    Setting("issue_prefix", _CFG + ", DB", "prefix of NEW issue ids", "any", "ALLOWED in the project file; BD_* STRIPPED", "config"),
    Setting("min_hash_length", _CFG, "length of NEW ids", "any", "ALLOWED; BD_* STRIPPED", "config"),
    Setting("max_hash_length", _CFG, "length of NEW ids", "any", "ALLOWED; BD_* STRIPPED", "config"),
    Setting("max_collision_prob", _CFG, "length of NEW ids", "any", "ALLOWED; BD_* STRIPPED", "config"),
    Setting("default_priority", _CFG, "priority of a `create` without -p", "any", "ALLOWED; BD_* STRIPPED", "config"),
    Setting("default_type", _CFG, "type of a `create` without -t", "any", "ALLOWED; BD_* STRIPPED", "config"),
    Setting("display.color", _CFG + ", NO_COLOR", "colour of text output (we ask for JSON)", "any", "ALLOWED; BD_* STRIPPED", "config"),
    Setting("sync.history_enabled", _CFG, "whether br keeps `.beads/.br_history` snapshots", "any", "ALLOWED; BD_* STRIPPED", "config"),
    Setting("inherited_context.enabled", _CFG + ", `BR_INHERITED_CONTEXT`", "adds parent text to `show` output", "off",
            "ENV BR_INHERITED_CONTEXT=0 (the env var beats the file)", "config"),
    Setting("sync.auto_flush", _CFG + ", flag", "export JSONL after each write; false leaves the JSONL stale", "true",
            "REFUSED in the project file (br breaks ties between spellings by hash order); BD_* STRIPPED", "config"),
    Setting("sync.auto_import", _CFG + ", flag", "import a newer JSONL before a command", "false on writes",
            "ARGV --no-auto-import on every write (WRITE_KEYS); REFUSED in the project file; BD_* STRIPPED", "config"),
    Setting("no_db", _CFG + ", flag", "JSONL-only mode: no database, so no owner guard at all", "false",
            "ENV BD_NO_DB=false (beats every spelling); REFUSED in the project file", "config"),
    Setting("db", _CFG + ", `BD_DB`, `BD_DATABASE`, `BEADS_DB`, metadata.json, redirect", "which database br opens", "<beads dir>/beads.db",
            "ARGV --db=<ours> on every call; env STRIPPED; REFUSED in the project file", "config"),
    Setting("actor", _CFG + ", `BD_ACTOR`, `BEADS_ACTOR`, flag", "who br records for a write and an import", "our agent id",
            "ARGV --actor on writes; ENV BD_ACTOR=<our id>; REFUSED in the project file", "config"),
    Setting("claim_exclusive", _CFG, "`update --claim` refuses a re-claim", "false (br default)",
            "ENV BD_CLAIM_EXCLUSIVE=false; REFUSED in the project file", "config"),
    Setting("lock_timeout", _CFG + ", flag", "SQLite busy timeout in ms (0 or huge breaks every write)", "br default (unset)",
            "BD_* STRIPPED; REFUSED in the project file", "config"),
    Setting("external_projects.<name>", _CFG, "path of another project's database for `external:` dependencies", "none",
            "REFUSED in the project file (any `external_projects.*`)", "config"),
    # --- files ---
    Setting(".beads symlink, beads.db symlink", "the repo", "another database", "none", "REFUSED (`workspace_error`)", "file"),
    Setting(".beads/redirect", "the repo", "another .beads (database, JSONL, config)", "none or a worktree of this repo",
            "REFUSED unless it names the .beads of a worktree of the same git repo (`_redirect`)", "file"),
    Setting(".beads/metadata.json database, jsonl_export", "the repo", "database and JSONL path", "inside .beads",
            "REFUSED when outside .beads; --db wins for the database", "file"),
    Setting(".beads/metadata.json deletions_retention_days", "the repo", "how long tombstones survive an import", "br default (unset)",
            "REFUSED when present", "file"),
    Setting(".beads/metadata.json backend", "the repo", "storage backend (unused by br 0.7.6)", "sqlite or unset",
            "REFUSED for any other value", "file"),
    Setting(".beads/routes.jsonl, <town root>/.beads/routes.jsonl, mayor/town.json", "the repo, ancestors",
            "`show`/`update`/`close`/`defer`/`delete`/`dep` of an id prefix run in ANOTHER database, past --db", "no routes",
            "REFUSED when a route line exists (`routes_error`)", "file"),
    Setting(".beads/issues.jsonl", "the repo", "rows br imports: owner, status, content", "only what the guard allowed",
            "ARGV --no-auto-import on writes; the guarded `sync` is the only import (`import_guard`)", "file"),
    # --- environment ---
    Setting("BEADS_DIR", "client environment", "which .beads br uses", "the client's own choice",
            "KEPT: same trust as BEADS_AGENT; `--db` is derived from it", "env"),
    Setting("BEADS_DB, BD_DB, BD_DATABASE", "environment", "database path (the flag beats them)", "none", "STRIPPED", "env"),
    Setting("BEADS_JSONL", "environment", "JSONL path br imports and exports", "none", "STRIPPED", "env"),
    Setting("BEADS_CACHE_DIR, BR_STARTUP_CACHE, BR_STARTUP_CACHE_DIR", "environment", "where br keeps its cache; a cached startup config",
            "none", "STRIPPED", "env"),
    Setting("BD_<any>", "environment", "every BD_X becomes config key x (see the table above)", "none", "all STRIPPED, then the pins below", "env"),
    Setting("BD_NO_DB, BD_CLAIM_EXCLUSIVE, BD_ACTOR, BR_INHERITED_CONTEXT", "environment", "see the config rows", "see them", "ENV (pinned)", "env"),
    Setting("BEADS_IDENTITY, BEADS_ACTOR, BEADS_FLUSH_DEBOUNCE, BEADS_REMOTE_SYNC_INTERVAL, BEADS_AUTO_START_DAEMON", "environment",
            "identity, flush timing, daemon", "none", "STRIPPED", "env"),
    Setting("BR_AGENT_NAME, BR_HARNESS, BR_MODEL, BR_SESSION", "environment", "who br records in events and capacity scopes", "none", "STRIPPED", "env"),
    Setting("BR_READ_ONLY, BR_MCP_READ_SNAPSHOT, BR_DISABLE_*", "environment", "br refuses writes / changes how it opens the database", "none", "STRIPPED", "env"),
    Setting("BR_OUTPUT_FORMAT, TOON_DEFAULT_FORMAT, TOON_STATS", "environment", "output format of commands that are not --json", "none", "STRIPPED", "env"),
    Setting("BR_HISTORY_*, BR_DOCTOR_*, BR_PERMISSIONLESS_FS_DIR, BR_FSQLITE_*, FSQLITE_*", "environment",
            "history size, doctor paths, SQLite trust", "none", "STRIPPED", "env"),
)

# Keys of `br config schema`, normalised (`norm`), that this table classifies. The canary test compares
# them with the installed br.
KNOWN_SCHEMA_KEYS = frozenset(
    "issue_prefix min_hash_length max_hash_length max_collision_prob default_priority default_type display_color "
    "sync_auto_flush sync_auto_import sync_history_enabled no_db db actor claim_exclusive lock_timeout "
    "external_projects inherited_context_enabled".split()
)

# What a project's `.beads/config.yaml` may set: keys that change only the shape of NEW ids, the colour of text
# output, or an output-only feature that `ENV` switches off. Spelling does not matter (`norm`).
ALLOWED_PROJECT_KEYS = frozenset(
    "issue_prefix prefix min_hash_length max_hash_length max_collision_prob default_priority default_type "
    "display_color sync_history_enabled no_history inherited_context_enabled".split()
)


def norm(key: str) -> str:
    """br treats `-`, `_` and `.` in a key as the same letter in most places (and as three different keys in
    a few). Everything is folded to `_` here, so no spelling can hide."""
    return re.sub(r"[-._]+", "_", key.strip().lower())


# What a prefix may be so that every id br makes from it passes `safety.validate_issue_id` (no leading `-`, at most 31 characters).
_PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,30}")


def project_config_error(listed: Iterable[str]) -> Optional[str]:
    """Why a project config.yaml (what `br config list --project` read from it: key -> value) is refused, or None."""
    bad = sorted({k for k in listed if norm(k) not in ALLOWED_PROJECT_KEYS})
    if not bad and isinstance(listed, dict):
        for k, v in listed.items():
            if norm(k) in ("issue_prefix", "prefix") and not _PREFIX.fullmatch(str(v)):
                return (f"unsafe .beads/{PROJECT_CONFIG}: `{k[:60]}` must be letters, digits, `_`, `.` or `-` (at most 31, "
                        "not starting with a symbol), or the village refuses the ids br would make from it")
    if not bad:
        return None
    shown = ", ".join(f"`{k[:60]}`" for k in bad[:10]) + (f" and {len(bad) - 10} more" if len(bad) > 10 else "")
    return (
        f"unsafe .beads/{PROJECT_CONFIG}: it sets {shown}. A repo's config may only set issue_prefix (or prefix), the id length "
        "and default priority/type keys, display.color, sync.history_enabled (or no_history) and inherited_context.enabled. The "
        "village sets the rest itself (database, actor, import/flush, locks, claim rules), because br would take "
        "them from this file"
    )


# --- routes.jsonl (br: config/routing.rs) ---------------------------------------------------------------------
_MAX_SMALL = 64 * 1024


def _route_lines(path: str) -> Optional[bool]:
    """True when `path` holds a route, False when it is absent or holds only blank/`#` lines (br ignores those),
    None when it cannot be judged (unreadable or large)."""
    if not os.path.isfile(path):  # br: `routes_path.is_file()` (follows a symlink); anything else is "no routes"
        return False
    try:
        if os.stat(path).st_size > _MAX_SMALL:
            return None
        with open(path, "rb") as f:
            text = f.read(_MAX_SMALL + 1).decode("utf-8", "replace")
    except OSError:
        return None
    return any(line.strip() and not line.strip().startswith("#") for line in text.splitlines())


def _town_root(start: str) -> Optional[str]:
    """br: the nearest ancestor (the start included) with `mayor/town.json`."""
    cur = start
    while True:
        if os.path.isfile(os.path.join(cur, "mayor", "town.json")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def routes_error(beads_dirs: Sequence[str]) -> Optional[str]:
    """A route sends an issue id to another `.beads`. Village ids always belong to the workspace's own database, so
    any route in the `.beads` br uses, in the one the workspace holds, or in the `.beads` of its town root, is refused."""
    seen: List[str] = []
    for beads in beads_dirs:
        beads = os.path.normpath(beads)
        town = _town_root(os.path.dirname(beads))
        for d in (beads, os.path.join(town, ".beads") if town else None):
            if d and d not in seen:
                seen.append(d)
    for d in seen:
        found = _route_lines(os.path.join(d, "routes.jsonl"))
        if found is None:
            return "unsafe .beads/routes.jsonl: not a small readable file"
        if found:
            return "unsafe .beads/routes.jsonl: a route sends an issue id to another database"
    return None


def metadata_error(meta: Optional[dict]) -> Optional[str]:
    """The `.beads/metadata.json` keys other than the two paths (`database` and `jsonl_export` are judged by the caller)."""
    if not isinstance(meta, dict):
        return None
    if "deletions_retention_days" in meta:
        return "unsafe .beads/metadata.json: deletions_retention_days changes what an import drops"
    if meta.get("backend") not in (None, "sqlite"):
        return "unsafe .beads/metadata.json: backend is not sqlite"
    return None


# --- the environment -----------------------------------------------------------------------------------------
_KEPT = frozenset({"BEADS_DIR"})
_PREFIXES = ("BD_", "BR_", "BEADS_", "FSQLITE_", "TOON_")

# The keys br reads from the environment under every spelling it reads them by, so the pin cannot lose a tie.
PINNED_ENV: Dict[str, str] = {
    "BD_NO_DB": "false",
    "BD_CLAIM_EXCLUSIVE": "false",
    "BR_INHERITED_CONTEXT": "0",
}


def is_br_variable(name: str) -> bool:
    n = name.upper()
    return n not in _KEPT and n.startswith(_PREFIXES)


def scrub_env(environ: Dict[str, str], actor: Optional[str] = None) -> Dict[str, str]:
    """`environ` without any variable br takes a setting from, plus the pins. `actor` is our agent id
    (empty when unknown: br then falls back to USER, which is what a stripped variable means)."""
    env = {k: v for k, v in environ.items() if not is_br_variable(k)}
    env.update(PINNED_ENV)
    env["BD_ACTOR"] = actor or ""
    return env
