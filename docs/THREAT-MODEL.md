# Threat model

Beads Village runs as one MCP server process per agent. All agents on a machine
run as the same OS user and share the workspace, `~/.beads-village/`, and the
`br` database. This page says what the tool-level guards defend against and
what they do not. Shared code: `beads_village/safety.py`, `beads_village/dispatch.py`.

## Who the attacker is

| Attacker | Example | Defended |
|---|---|---|
| Confused or prompt-injected agent | passes `id="--db=/other/.beads/beads.db"`, `team="../../x"`, `ttl=1e9`, `ws="/"` | Yes |
| Hostile repo files | committed `.mail/*.json`, `.reservations/x.json` with odd types, `.mail` symlink, `.beads-village/bin/bv`, `agents.json` | Yes |
| Hostile message text | a `done:--db=...` subject, Rich/Textual markup in a role or title, a spoofed sender field | Yes |
| Another process running as the same OS user | reads `/proc/*/environ`, edits lock files, runs `br` or `sqlite3` directly | **No** |
| Another OS user | reads `~/.beads-village/` | Partly: dirs 0700, files 0600 |

## What is not a security boundary

- **Same-user processes.** They can read every file and env var and run `br`
  themselves. Reservations are advisory locks. Tokens, signatures or a team
  secret would sit in files they can read, so none are added.
- **Teams.** A team is a separate namespace for mail and the registry, not an
  access boundary. `init(team=)` can switch teams (documented behaviour).
- **`leader`.** `init(leader=true)` is self-granted. No security check may
  depend on it.
- **`BEADS_AGENT`.** It is set by the client and is the agent's identity. A
  process that can set it can act as that agent.

## Decisions

1. **Ownership.** An issue's owner is the `br` assignee, set by `claim` through
   `--actor`. A tool argument never carries an agent id. The rule is enforced in
   the one place that writes `br`, `BeadsBackend.run` (`cli_backend._OWNED`):
   for `update`, `close`, `defer`, `undefer`, `delete` and `dep add` (first id)
   it reads the issues fresh, calls `safety.assert_owner` on each, and refuses
   the whole call with code `NOT_OWNER` if one is another agent's. For `update`
   and `close` it also adds `--if-unchanged <updated_at>` from that read, so the
   check and the write cannot race. Because br has no such flag for `defer`,
   `undefer`, `delete` and `dep add`, the sink holds one cross-process lock per
   workspace (`owner.lock` in `~/.beads-village/.workspaces/<hash>/`) across the
   read and the write of every guarded command. Tools do not check by hand, so a new tool
   cannot skip it. Unassigned issues stay open to everyone. `delete` skips an
   already closed issue (cleanup of old closed issues is maintenance).
   Taking over another agent's claim goes through `reclaim` only
   (`coordination reclaim` is the one exempt command). The default id
   `agent-<pid>` changes on restart: set `BEADS_AGENT` to keep ownership.
2. **Workspace.** `init(ws=)` stays. `safety.resolve_ws` resolves with realpath;
   the target must exist and be inside the startup `BEADS_WS` or a root in
   `BEADS_ALLOWED_WS` (path-separator list). `BEADS_ALLOW_ANY_WS=1` is the
   escape hatch. On any failure, `WS` and `TEAM` are left unchanged: state is
   set only after every check passes.
3. **Names.** Team, agent and issue ids are validated by regex
   (`validate_team`, `validate_agent`, `validate_issue_id`) before they become a
   path, a file name or an argv token.
4. **argv.** A user value that becomes a `br`/`bv` positional must not start
   with `-` (`argv_arg`, `argv_ids`). `cli_backend` also puts `--` before user
   positionals and always appends its own `--actor` and its own
   `--db=<workspace>/.beads/beads.db` (`$BEADS_DIR/beads.db` when the client set
   that variable). No grammar entry accepts `--db`, so no caller can set one.
   The workspace's `.beads` is never searched upward. Spike on br 0.7.6: `--`
   works for show, update, close, defer, undefer, graph, dep.
5. **Files from the repo are untrusted.** Read them with `load_json_dict`
   (size cap, no symlink, no FIFO, never raises) and `skip_bad` per entry.
   Parse times with `parse_ts` (tz-aware, int, junk, future clamp). Liveness
   data is advisory and never decides ownership.
6. **Files we write.** Dirs 0700 via `private_dir`, files 0600 via
   `open_private`/`write_atomic`, symlinks refused (`O_NOFOLLOW`, `lstat`).
   Existing loose modes are tightened on open.
7. **Locks.** One cross-platform `file_lock` with our own deadline (no Windows
   10 s cliff). Reservations are advisory; caps (50 paths per call, ttl 1-3600)
   limit hoarding. No leader exemptions.
8. **Tool arguments.** Every call goes through `dispatch.call_tool`: schema
   check (unknown arguments rejected, bounds, enums, strict booleans, NUL and
   lone surrogates refused), then `intent`/`full` handling, then the tool.
   Rejected calls return `isError` with code -32602 and a fixed message that
   never echoes the value. Other exceptions return `internal error`; the detail
   goes to the server log (stderr) only.
9. **A repo cannot point `br` at another database.** `br` follows
   `.beads/redirect`, `config.yaml` `db:` and a symlinked `.beads` to other
   projects' data. The forced `--db` wins over `redirect` and `db:`; since round 12 a
   `config.yaml` that sets `db:` (or any other key, see 10) is refused too.
   `workspace_error` refuses what the flag cannot beat: a symlinked `.beads` (unless the client named it with
   `BEADS_DIR`), a symlinked `beads.db`, a `.beads/redirect` that is not a
   link to a sibling worktree, and `metadata.json` paths outside `.beads`. The
   one redirect that is followed (so git worktrees work) must be a single hop to
   a directory named `.beads`, by a path without symlinks, whose checkout shares the
   git common dir of this one. The claim is proven from both sides without running
   git: a linked worktree's `.git` file names a gitdir whose `commondir` gives the
   common dir, that gitdir sits in `<common>/worktrees/`, and its `gitdir` file
   points back at this `.git`. A hostile checkout cannot forge the other side. The
   forced `--db` then names the target, and the owner lock is keyed by that
   database. Everything else is refused with a hint to set `BEADS_DIR`. Residual: a
   worktree that was deleted without `git worktree remove` leaves its record in the
   common dir, and a new checkout at the same path passes the proof (it is the same
   repository by git's own definition); a main checkout made with
   `--separate-git-dir` is refused (set `BEADS_DIR`).
10. **br takes settings from the repo and the environment (round 12).** `br` 0.7.6
   reads `.beads/config.yaml`, `metadata.json`, `redirect`, `routes.jsonl` and the
   JSONL (all of them come with a `git pull`) and about forty environment variables.
   Rounds 6 to 11 each closed one such input (`db:`, `redirect`, `no-db`, ...). Round
   12 closes the class, in `beads_village/br_settings.py`, which holds ONE table
   (`SETTINGS`: key, source, effect, safe value, how it is held; the same table is in
   the R12 report):
   - **The environment br sees is built, not inherited** (`trusted_env`): every
     `BD_*`, `BR_*`, `BEADS_*` (but `BEADS_DIR`, the client's own choice), `FSQLITE_*`
     and `TOON_*` variable is dropped, because `BD_<x>` is read as config key `x`;
     then `BD_NO_DB=false`, `BD_CLAIM_EXCLUSIVE=false`, `BR_INHERITED_CONTEXT=0` and
     `BD_ACTOR=<our agent id>` are set (the env var beats every spelling in a file).
   - **A repo's `config.yaml` is an allow-list.** It may set `issue_prefix`, the id
     length keys, `default_priority`, `default_type`, `display.color`,
     `sync.history_enabled` and `inherited_context.enabled`: nothing that changes the
     database, an owner, the import or flush, the actor, claim rules or locks. Any
     other key, in any spelling or YAML shape, makes the workspace unsafe
     (`UNSAFE_WORKSPACE`, the message names the key). An allow-list, because br keeps
     several spellings of one key (`no-db`, `no_db`, `no.db`, `sync.auto_import`,
     `sync.auto.import`) and picks between two of them by hash order, so an
     environment pin cannot be trusted for every key. The file is read by br itself
     (`br config list --project --json`, once per distinct content, cached by hash),
     so no YAML is parsed here.
   - **`routes.jsonl`** (or one in the town root named by `mayor/town.json`) holding a
     route is refused: br would run `show`/`update`/`close`/`defer`/`delete`/`dep` of
     that id prefix in ANOTHER database, past `--db`. `metadata.json` with
     `deletions_retention_days` or a `backend` other than sqlite is refused.
   - **A canary** (`tests/test_sec_r12.py::TestBrUpgradeCanary`) fails when the
     installed br is not `REVIEWED_BR_VERSION`, or when `br config schema` gains,
     loses or re-spells a key the table does not classify, or when `br init` writes
     anything but the two metadata keys and a comment-only config. A br upgrade is
     therefore a review of the table.
   - Not covered: the user's own `~/.config/beads/config.yaml` and
     `~/.beads/config.yaml` (same trust as the environment; the pins above beat them
     for `no_db`, `claim_exclusive`, `actor`; `sync.*`, `lock_timeout` and the id keys
     from there still apply), the database's own config table, and a person running
     `br` by hand. br reads a private copy of the bytes that were hashed, so a rewrite of
     the repo's file during the check cannot give other content a verdict; br's own
     later read can still differ from the check, and the pins and `--no-auto-import`
     hold then. A failed br run is never cached. `issue_prefix` must be letters, digits,
     `_`, `.` or `-` (at most 31, no leading symbol). Every br process is started with
     the absolute path of the trusted `br` (`executable=`), so an all-relative `PATH`
     cannot run `./br` from the repo. `bv` children get the scrubbed environment.
     `bv` tools (the five robot tools, `bv_tui`, `village_tui`) call `workspace_error`
     like every br call (R14): bv follows the same `.beads` redirects.
11. **Never run what the repo ships: one rule for every program (R14).** A repo, or
   an npm dependency of it, can plant a file named `br`, `bv`, `python3` or `xterm`.
   `npx` and `npm exec` put `<cwd>/node_modules/.bin` and the `node_modules/.bin` of
   every parent first on `PATH`, so an absolute `PATH` entry is not safe by being
   absolute. The rule (`beads_village/programs.py`, `bin/lib/exec.js` `trustedDirs`)
   keeps a `PATH` directory only if it is absolute (on Windows: a drive path; a UNC share is
   never trusted),
   is not a `node_modules/.bin`, and is not inside the CWD or the workspace after
   resolving symlinks. A directory that is `$HOME`, contains it, or is a filesystem
   root is not treated as a repo (a client started from `~` or `/`). The lookup is our
   own walk, one directory at a time (`programs.find`, `find_all`; `PATHEXT` on
   Windows): `shutil.which` is not used, since on Windows it tries the CWD first even
   with an explicit path. It is used for `br` (`require_br`), `bv` (PATH, `BEADS_BV`,
   `GOPATH`, `~/go/bin` all pass `trusted_dir`), terminal emulators and the tool
   list. The Node launcher finds Python with it and hands every child the filtered
   `PATH` (`trustedEnv`), so a server started by `npx` and one started by hand give
   `br`, `bv` and the terminal launcher the same `PATH` (`trusted_env()` filters again).
   `tests/trusted_dirs_table.json` is the one table both sides are tested against
   (Linux and Windows spellings); change one side and the other fails.
   A link named like the program in a trusted directory is followed: if it leads into
   the repo it is skipped. A deleted CWD does not stop the lookup (the other roots
   apply). On Windows a UNC share is not trusted at all, `\\\\?\\C:\\x` is read as
   `C:\\x`, trailing dots and spaces of a segment are dropped, and an entry with a `:`
   after the drive (alternate data stream) is refused.
   A client started with a CWD that holds the tools (`/usr`, `/opt/homebrew`) loses all of them by
   this rule; the error then names the directory and why (`programs.why_missing`, `whyMissing` in
   the Node launcher) instead of saying only "not found". `BEADS_BV`, `GOPATH`, `~/go/bin` and
   `/usr/local/bin` candidates of `bv` pass the same test as a PATH hit, links included
   (`programs.trusted_file`).
   Residual: names are compared as text after `realpath`, so a case-insensitive file
   system that spells the CWD in another case is not folded (macOS); a program the
   user installed under the CWD or the workspace is not found (put it elsewhere); the
   Windows branch is tested against the table, not on Windows.

## Residual risk

Windows paths and ACLs, NFS flock semantics, Windows reserved names
(`CON`, `NUL`) as team names, and `br` 0.8+ flag changes are not covered.
The Windows branch of `file_lock` is untested.

Known limits:

- **Owner check covers village agents only.** The read-check-write runs under one
  lock, so two Beads Village servers cannot interleave (a write that waits on br's
  own DB lock for seconds is still ordered). A process that runs `br` directly, or
  `br sync --import-only` run by hand, is not covered.
- **One road for a JSONL change into the database (round 10).** br imports a newer
  JSONL before any write command, even one that then fails, and that import can
  change an owner. So `BeadsBackend._build` sends `--no-auto-import` with every
  write (`create`, `update`, `close`, `defer`, `undefer`, `delete`, `dep add`,
  `coordination reclaim`; the set is `WRITE_KEYS`). br 0.7.6 does not import on a
  read: it stops with `SYNC_CONFLICT` (a test pins this, and re-check it when br
  is upgraded). `create`, which reads nothing first, is also refused while the
  JSONL has an unimported change, and a pull that lands after that probe cannot
  wedge the workspace (R14): every write is sent with `--no-auto-flush` (br's own
  auto-flush exports every dirty row, and a row br has no earlier line for, a new
  issue or one whose first export failed, is appended to a JSONL it did not import and
  the file is recorded as exported, so `sync` imports nothing and br refuses every
  export: reverify-r11 `r11i`; the R14 break review reached it through an owned write
  after a failed export), and the village exports with br's guarded `sync --flush-only`
  under the same owner lock (`BeadsBackend._written`, `_export`). br refuses that export while the JSONL holds a change the database
  lacks, leaving everything as it was: the reply of `add` carries a `warn` ("Saved in
  the database, not yet in .beads/issues.jsonl ... Call sync()"), and the next
  `sync()` imports the pull (guarded) and then exports the new issue. A failed or timed-out export
  is a `warn` on the reply. Every write tool carries it, through one helper
  (`cli_backend.attach_warn`): `add` (saved, do not retry), `claim`, `update`, `done`, `assign`, `reclaim`,
  `defer`, `undefer` and `cleanup(issues=true)`. A claim or a close that sits only in the database says so, and
  `done` says to call `sync()` before the session ends (the agent restarts after `done`, so nobody else will).
  The text is ours and bounded: br's message passes through `_plain` (no control character, no advice that
  names a br command, never empty), and the export counts as failed by the key `error` or a `code`, not by
  a message that is not empty (a hostile id in br's message once blanked it, R15 P3-1). Cost: one `br sync
  --flush-only` per write (it exports the whole database; fine for the <200 open issues
  the docs recommend). **An id renamed in the JSONL is a limit, not a bug:** the
  import does not create the renamed row, the database lacks it, and br refuses to
  export over it (`Export would lose 1 issue(s): <id>`). Both ways out lose something
  the village will not decide: `--force` deletes the peer's row, `br sync --merge` is
  an unguarded import (it can change an owner). So `sync()` returns `ok: 0`, names the
  rows only the JSONL has (`ids`, validated) and says what a person does (read
  `git diff .beads/issues.jsonl`, then `br sync --merge` or revert the rename); the
  database, the owners and the JSONL stay as they were, and every read keeps working
  (a test pins that the JSONL is not touched and that `--force`, `--merge` and
  `--rebuild` are not in the grammar). **The import is judged by its effect, not by a prediction (round 18).**
  `sync()` used to predict what br would write: it re-read the JSONL and re-implemented br's matching (id,
  trimmed `external_ref`, content hash, trim rules, the 50-id plan preview, hidden templates). Rounds 10, 12, 16
  and 17 each found one more rule it had missed, so mirroring br was the root cause. Now, under the owner lock,
  `_trial_import` (1) reads the JSONL once into a snapshot and hashes it, (2) copies the database with SQLite's
  backup API into a private 0700 directory of the village's own data (outside the repo), with the project's
  `config.yaml` and `metadata.json`, (3) runs the same `br sync --import-only` (same argv, same scrubbed
  environment) on that private copy against the snapshot bytes, and (4) reads every issue somebody holds, from the real
  database and from the copy, straight from the `issues` table (read-only; templates and tombstones included,
  which no br command shows). A change to the assignee, the status or the template flag of a held issue, or a
  held row that is gone, is a change to review: the import is refused with the ids and a `digest` of the bytes judged, and `sync(accept=[ids], digest=...)`
  imports exactly those ids and exactly those bytes (below). Only then does the real import run, and it reads the SAME bytes: the snapshot is
  written to a private file and named to br with `BEADS_JSONL` and `--allow-external-jsonl` (br otherwise reads
  `<the --db directory>/issues.jsonl` whatever `BEADS_DIR` says, so a `git pull` that lands between the check and
  br's open can no longer change what is imported; a break review found that window, R18 break P1-1). The copy
  and the snapshot are removed whatever happens. How br arrives at the effect (which key it matched a row by) is
  not modelled any more, so a new br rule cannot open a hole in it. What stays as guards: a line that is not a
  JSON object with an `id` refuses the import (br would refuse it too; a line the village could not read was once
  skipped while br read it, R17 P1-1); the trial must read the snapshot it was given (br's own plan names the file,
  and it is compared); a database whose `issues` table lacks `id`, `assignee`, `status` or `is_template` (a br
  other than the 0.7.6 this was written against) fails closed; and the claimed issues are read again after the
  real import, with an unapproved change put back. A refusal shows br's error code and the JSONL line number, not
  br's text, which quotes what a peer wrote (an id or a title).
  The portable history file next to the JSONL (`issues.history.jsonl`, which br reads with it) is snapshotted and
  imported the same way, and when there was no JSONL at the check, br is pointed at a snapshot path that does not
  exist, so a file that appears later is never read by that import (the next `sync()` judges it). br takes its JSONL
  write lock next to the file it reads, which is now the private snapshot: an import can overlap a flush or
  auto-flush run by hand (village agents are serialized by the owner lock). No silent loss was found; the worst
  case is a stale stored hash, which makes the next flush answer `SYNC_CONFLICT`.
  Limits: a JSONL that changes between the snapshot and the end of `sync()` is not imported blindly: the import
  took the snapshot, and the next `sync()` judges the new file; a `br` run by hand can still write; a mass
  rename imports, and br then refuses the export over rows the database lacks (named with `ids` and a hint,
  below); the cost is a copy of the database and a second import per `sync()` under the owner lock (about twice
  the time; with 20000 issues the trial can pass the 30 s timeout and `sync()` then refuses, as the real import
  already did at about twice that size); a `bv-trial-*` directory a crash left is removed by the next trial, except
  one the user cannot delete (it stays, harmless). br previews at most 50 ids of a plan and the check does not depend
  on it: `br sync --reconcile --dry-run` is used only to learn which file br will read.
  The village never
  passes `--force`. A pull that carries a newer edit of an issue that was closed (or changed) only locally
  reopens it on the next `sync()`: br's import takes the newer row, as it did before R14. `done` therefore
  says to call `sync()` before the session ends, so the close is in the JSONL before a pull can overwrite it. The imports left are
  `sync()` and the one `init` does, both through `BeadsBackend.run_import`, and
  `doctor(repair=true)`, which rebuilds a missing or damaged database from the JSONL
  (a database that does not exist has no claim to protect, like a fresh clone; a
  damaged one is rebuilt the same way, so whoever can damage `beads.db` can also
  choose the owners from the JSONL, which is the same power as deleting it; on a
  healthy database it keeps owners). The guard does not judge timestamps, and it compares only assignee,
  status and the template flag: the title,
  description and notes of a claimed issue are not compared, so a JSONL change
  can rewrite what an agent reads in its own claim. **The post-import check** (a last guard, since br now reads the snapshot; the check is not atomic with a `br`
  run by hand): after the import the claimed issues are read again; any whose
  assignee or status changed is put back (`br update --assignee --status
  --no-auto-flush`, so the JSONL is left for a person to read) and the call
  reports each id with what it found (`ok:0`, "put back"). An accepted id is
  checked against the row the reviewer saw, not exempted: the reviewed row is the one in the snapshot the `digest` names. The restore runs under
  the owner lock, as does `reclaim`, so a legitimate takeover cannot land inside
  an import. The effect check reads who holds what from the table, because `br list`
  does not show template rows; a JSONL row with `is_template` for a
  held issue is refused like an owner change. Residual: a row that the racing
  writer turns into a `tombstone` cannot be restored (`br update` and `reopen`
  refuse tombstones): the reply says so, naming the id (the row stays readable
  with `show`, so a person can `br create` it again); a `br` run by hand in
  that window can still write; the JSONL stays newer than the database until a
  person imports or reverts it. `done` never syncs. The refusal names the ids; until a
  person imports or reverts the JSONL, br answers `SYNC_CONFLICT` to every read
  (a single edit of `issues.jsonl` can freeze reads for all agents: a known
  cost of failing closed). The way out: after reading the diff, `sync(accept=[ids], digest=<digest>)`
  imports exactly the ids named, from exactly the bytes the digest names. The digest is in the refusal
  (`results[].digest`): sha256 of `beads-village-accept-v1\n`, then for the JSONL and then for its
  `issues.history.jsonl` either `absent\n` or `<length>\n<bytes>` (R19 P3-1; a person can recompute it
  with `sha256sum`-style tools over those bytes). `accept` without `digest` (or the reverse) is `-32602`; when a claimed issue would change and the digest is not
  the current one (the file changed since the refusal, so it is not what was read), the import refuses again with the new digest and the ids, and
  imports nothing; the real import reads the same snapshot the digest was made from. When no claimed issue would change the
  import is an ordinary `sync()` and the digest is not compared (the owner rule does not depend on it). The digest covers the file
  br reads (`.beads/issues.jsonl`, or the file `metadata.json` names as `jsonl_export`) and the history file next to it, so a person
  reviews both: `git diff` shows only tracked files (P3 of the R20 break review). Read the diff after the refusal:
  a change between your reading and the refusal is not covered. It is refused when an id is not named, and for an
  agent that holds a claim of its own (a worker has a stake in the outcome). It is
  advisory like `leader`: any process of the same user can run
  `br sync --import-only`, and an agent without a claim can call `accept` with the
  digest without a person having looked.
  `create --deps blocks:<id>` adds a dependency to an issue another agent owns and
  is not guarded.
- **A closed issue can be deleted by anyone** through `cleanup(issues=true)`
  (it has no claim left). `assign` now needs the issue to be unassigned or yours.
- **Wide locks.** The whole-workspace rule is structural (round 8): a pattern
  must start at a literal directory, or be one top-level name or glob. A first
  segment with a wildcard and more after it, or `**` in the first segment, is
  refused, and so is `.`. That closes `**/[a-z]*`, `**/*.*`, `**[/]*`, `**` + U+200B and the
  rest of their family, at the cost of `**/*.py` (use `src/**/*.py`). Lock files
  read from disk go through the same rule. What stays: a lock on a big literal
  directory (`src`), and a one-segment glob (`*`, `*.md`) names top-level entries only, so it
  conflicts with other one-segment globs and plain top-level names, not with
  patterns below a directory. Locks granted before round 8 with a refused shape
  (`**/*.py`) are no longer enforced after the upgrade: re-reserve them as
  `src/**/*.py`. Bounded by 100 per
  agent, ttl 1 hour, advisory.
- **More than 1000 live lock files** (about 11 agent ids at the quota of 100, or a
  hostile repo) close `reserve` until files expire (at most 1 hour). Expired files
  (and unusable ones older than an hour by mtime, past or future) are removed
  first, and so are unusable files and locks older than 10 minutes whose agent the
  registry has not seen within the last hour (a forged id nobody can `release()`;
  no lock outlives an hour, so a quiet real agent keeps its locks). The rule applies
  only to a flooded directory, and only when this agent is in the registry itself.
  Residual: forged locks under the id of a real agent that is registered stay until
  they expire, and only that agent can `release()` them. The error names the agent
  ids holding the most. Reads work. A rejected
  `reserve` reads the directory once (20 000 files: about 0.8 s under the lock).
- **Lock scan cost.** A lock whose literal prefix matches the requested path (or
  that starts with a wildcard) is matched by a small automaton, with a lazy
  transition cache per pattern. Worst case measured: 980 locks of 1000
  characters, 8 wildcards each, against a 1000 character path: about 0.3 s under the
  flock (it was about 1.2 s). The event loop is blocked meanwhile.
- **Store size.** `context.db` is capped at 40 MiB of pages plus a 4 MiB WAL (the
  16 MiB text cap alone allowed about 46 MB plus a 49 MB WAL). The FTS index is
  merged first when the file looks full (evicted rows linger in it), then the
  oldest outputs go. A same-user process can still fill the disk another way.
- **Stored output and mail are per agent id, and the id is self-chosen.** The
  context store and the mail databases live in `~/.beads-village/` (outside the
  repo), so a repo cannot ship one. Another same-user process can still write rows
  tagged with your agent id.
- **`assign` is gated by `leader`, which is self-granted.** It only adds a role
  label, and since round 6 it is refused on an issue another agent has claimed.
- **Installer trust.** The setup wizard verifies the sha256 of the pinned
  `install.sh`; that script then trusts GitHub release assets. A project `.npmrc`,
  a local `node_modules/beads-village` and pyenv/asdf shims that read
  `.python-version` from the current directory are not handled.
- **Mail is deleted by age, by a clock the same user controls.** Mail older than
  `BEADS_MAIL_RETENTION_DAYS` (14 by default) is pruned from both mailboxes, so a
  process that sets the system clock far forward (or edits `mail_meta` / `created_at`
  in the database) can make the next prune delete mail early. Same-user processes
  can already delete the files, so no boundary moves. What the server itself
  guarantees: a bad env value means 14, a clock set back deletes nothing, a
  `created_at` that is not a number or lies in the future is never deleted, one
  pass an hour per database, one transaction, and an error leaves the mailbox as it
  was. An unacked `ack_required` message outlives the retention but not `4 x` it.
- **Legacy mail.** Senders of old `.mail/*.json` files are shown as
  `legacy:<file>` and are never an agent id.
