# AGENTS.md - Beads Village

AI agent guide for multi-agent task coordination via MCP.

**Backend**: `br` ([beads_rust](https://github.com/Dicklesworthstone/beads_rust)).

---

## Quick Start (MUST DO FIRST)

**CRITICAL**: Always call `init()` BEFORE any other Beads tool.

```
# Standard agent
init() → claim() → reserve(paths=[...]) → [work] → done(id, msg?) → RESTART SESSION

# Leader agent
init(leader=true) → add(title, tags=["fe"]) → assign(id, role)

# Worker agent
init(role="fe") → claim() → reserve(paths=[...]) → [work] → done(id, msg?)
```

> `start_tui` param is deprecated/no-op. Use `village_tui()` to launch dashboard manually.

> **Your agent id is your identity.** It is `BEADS_AGENT`, or `agent-<pid>` when unset. `done` and `update` only work on issues you own (the `br` assignee set by `claim`), and the default id changes on every restart. If you must resume your own claim after a restart, start with the same `BEADS_AGENT`, or use `reclaim()`.

> **Arguments are strict.** Every tool rejects unknown arguments, wrong types and out-of-range values with error code `-32602` (nothing runs). See [Argument rules](#argument-rules).

---

## Decision Trees

### Starting a Session
```
Am I starting work?
├─ Yes → init() first, ALWAYS
│   ├─ Leader/coordinator? → init(leader=true)
│   ├─ Specialty? → init(role="fe")   # or be, mobile, devops, qa
│   └─ General → init()
└─ Already init'd → claim() or ls(status="ready")
```

### Getting Work
```
What task should I work on?
├─ Worker with role → claim() (auto-filters)
├─ Next priority → claim()
├─ See options → ls(status="ready", limit=5)
├─ Specific task → show(id="...")
└─ No tasks → add(title="...", desc="...")
```

### Before Editing Files
```
About to edit files?
├─ Yes → reservations() first
│   ├─ No conflicts → reserve(paths=[...], reason="br-xxx")
│   └─ Conflicts → WAIT or msg() the holder
└─ Just reading → no reservation needed
```

### Completing Work
```
Task done?
├─ Fully complete → done(id, msg?="what I did")
├─ Blocked → add() blocker issue, release(), switch tasks
├─ Found side work (>2 min) → add(title, typ="bug/task")
└─ Need to pause → release() files, don't call done()
```

---

## Common Mistakes

**1. Not calling init() first** — Every other tool will fail. Always `init()` first.

**2. Editing without reservation** — Always `reservations()` then `reserve(paths)` before editing.

**3. Issues without description** — Always include `desc` with context: what, why, where found.

**4. Not releasing when switching** — `release()` before `claim()`-ing a different task.

**5. Leaving stuck work** — If a task sits `in_progress` with a dead owner, `reclaim()` it instead of making a duplicate.

---

## Tools Reference

### Lifecycle
- `init(ws?, team?, role?, leader?, start_tui?)` → `{ok, agent, ws, team, role, warn?}` — Start of EVERY session (`start_tui` param is deprecated no-op; use `village_tui()` instead)
  - `init` also does the one guarded import of the JSONL (see `sync`). `warn` names why it was refused: a JSONL change to a claimed issue, for a person to review. `warn` also says so, once per process, when the installed `br` is not the version the village's settings table was reviewed against (`REVIEWED_BR_VERSION`): a newer br may read a setting or repo file the village does not check
  - Works in a git worktree whose `.beads/redirect` points at the main checkout's `.beads` (role, team and registry are set; no database is created in the worktree). If the main checkout has no database yet, run `init()` there first
  - `ws` must exist, be a directory, and sit inside the workspace the server started in or a root listed in `BEADS_ALLOWED_WS` (see [Environment variables](#environment-variables)). Anything else is refused
  - `team`: letters, digits, `.` `_` `-`, starts with a letter or digit, at most 64 characters, no `..`. `role`: same characters, at most 32
  - All or nothing: if any check or step fails, workspace, team, role and leader stay as they were
  - `leader=true` is a label you give yourself. It is not checked by anyone and grants no access
- `claim()` → `{id, t, p, s, score}` or `{ok:0, msg}` — Atomically claim the best-ranked ready task (auto-filters by role, never double-assigns)
- `reclaim(id?)` → `{claims, reclaimable}` or `{ok, id, from}` — List stale claims; with `id`, take over an abandoned one (owner dead, no live lock)
- `update(id?, plan?, note?, check?, ac?)` → `{ok, id, ac_left}` — Write the plan before coding, log notes, tick acceptance items. Owner only: refused if the issue is assigned to another agent (unassigned issues are open). If the issue changed between the read and the write, you get an error: retry
- `done(id, msg?, force?)` → `{ok, done, hint}` — Complete task, auto-releases your files. Owner only (unassigned issues are open). Refuses while acceptance items are unticked; `force=true` skips only that check, never the owner check. If the issue changed after it was read, run `show` and call `done` again. If the issue closed but your locks could not be released right then, you still get `ok:1` with a hint: call `release()` later or let them expire
- `batch(ops, queries?, stop_on_error?, max_chars?)` → `{ok, ran, results}` — Run several tools in one call, e.g. `batch(ops=[{tool:"init"},{tool:"claim"},{tool:"reserve",args:{paths:["src/**"]}}])`
  - 1-20 ops. Not allowed inside a batch: `batch`, `village_tui`, `cleanup`, `doctor`, `reclaim` (each op fails with `tool not allowed in batch`)
  - At most 10 write ops (any tool that is not read-only, e.g. `add`, `update`, `msg`, `claim`, `reserve`, `done`). More than 10 and the whole batch is refused before any op runs
  - Ops cannot carry `intent` or `full`

### Issues
- `add(title, desc?, typ?, pri?, tags?, parent?, deps?, ac?)` → `{id, t, p, typ, tags, warn?}` — Create issue; `ac` = acceptance checklist. `warn` = "Saved in the database, not yet in .beads/issues.jsonl": a `git pull` changed the JSONL while the issue was written (or the export failed or timed out), br refused to export over it, nothing was lost and the issue is saved, so do not add it again; call `sync()` (imports the pull, then exports). `claim`, `update`, `done`, `assign`, `reclaim`, `defer`, `undefer` (and `cleanup` with `issues=true`) answer the same `warn` when their export was refused; after `done`, call `sync()` before you end the session `warn` also says when the link to `parent` was not saved
- `assign(id, role, notify?)` → `{ok, id, role}` — Add a role label to an issue and notify the team. Leader only by convention (`init(leader=true)`; self-granted, not a security boundary). Refused with `NOT_OWNER` if the issue is claimed by another agent (use `reclaim`). Returns `error` if `br` fails
- `ls(status?, limit?, offset?)` → issue list — Filter: open/closed/ready/in_progress/all
- `show(id)` → full issue object — Get details

### File Locking
- `reserve(paths, reason?, ttl?, mode?, region?)` → `{granted, conflicts}` (a refused pattern: `{granted: [], errors: [{path, error}]}`) — Lock before editing. `paths` may be files, dirs, or globs (`src/auth/**`)
  - Limits: 1-50 paths per call, each at most 1024 characters, at most 8 wildcards per pattern; `ttl` 1-3600 seconds (default 600); at most 100 active locks per agent. Out of range is an error, not a clamp
  - Paths must stay inside the workspace. A symlink is resolved first, so a link and its target are one lock; a link that leaves the workspace is refused
  - A pattern must start at a literal directory. Refused ("whole workspace"): `.`, and any pattern whose first segment has a wildcard and is followed by more (`*/x`, `a*/b`, `[a-z]/**`), or has `**` in it (`**`, `**/x.py`, `**/*.py`, `**[/]*`). Allowed: `src`, `src/**`, `src/**/*.py`, and one top-level name or glob (`README.md`, `*.md`). Use `src/**/*.py`, not `**/*.py` (contract change, round 8)
  - A directory lock (`src`) also conflicts with a glob that can match inside it (`src/**/x.py`). `*` stays within one directory level
  - Locks are advisory, and a lock file cannot last longer than 1 hour whatever it says. A directory holding more than 1000 lock files first drops the expired ones; if it is still over 1000 live files, `reserve` fails closed with an error that names the agent ids holding the most files (they can `release()`; a file expires within 1 hour). In a flood, an unusable file, or a lock older than 10 minutes whose agent the registry has not seen for an hour, is dead and removed, so forged agent ids cannot hold the directory shut
  - A busy lock file gives `lock busy, try again`: retry
  - `mode`: `"exclusive"` (default) or `"shared"` (concurrent access with region hints)
  - `region`: edit scope hint (e.g., `"auth middleware lines 50-120"`)
  - A granted one-segment glob (no `/`) that matches a directory name (`docs*` and the directory `docs`) covers that name only, not the files below it: the reply has `notes` and tells you to reserve `docs/**`
  - Auto-notifies team on reserve/release/conflict/TTL expiry
- `release(paths?)` → `{released}` — Unlock your own locks, exclusive and shared (empty=all of this session's)
- `reservations()` → active locks list — Shows mode, region, and expiry

### Messaging
- `msg(subj, body?, to?, global?, cc?, thread?, ack_required?, importance?)` → `{ok, id}` — Send message. `to` and `cc` must be valid agent ids, or `to="all"` to broadcast
  - Broadcast: `msg(subj="...", body="...", global=true, to="all")`
  - Direct: `msg(subj="...", to="agent-id", global=true)`
  - Thread: `msg(subj="...", thread="br-42")`
- `inbox(n?, unread?, global?, thread?, all?)` → message list — Check messages. Read and ack state is kept per agent, so a broadcast shows as unread for each agent until that agent reads it. If one mailbox cannot be used safely, the other is still returned plus a `{"f":"!system","s":"warning: ..."}` item
- `search_messages(query, status?, limit?)` → search results — FTS5 search across subjects and bodies. Returns only messages addressed to you or to `all`, or sent by you; newest first
- `ack_message(id, global?)` → `{acked, message_id, global}` — Acknowledge a message. Sends a reply to the sender only if the message had `ack_required`
  - Without `global`: acks in the one mailbox (workspace or team) that has this id for you. If both have it, nothing is acked and you get `{"acked":false,"ambiguous":true,"matches":["local","global"]}`: call again with `global=true` (team) or `global=false` (workspace)
  - Not acked: `reason` is `not found` or `already acked`
- **Mail retention** — Mail is deleted automatically. A message older than `BEADS_MAIL_RETENTION_DAYS` (default 14) is deleted from the workspace and the team mailbox, together with its receipts, recipient rows and search entry (so `search_messages` no longer finds it, and `ack_message` answers `not found`). Exact rule, with retention R: delete when `created_at < now - R days` and (the message has `ack_required=false`, **or** every named recipient has acked it, **or** it is older than `4 x R`). So an `ack_required` message nobody has acked is kept until `4 x R` (56 days by default) and a dead agent cannot pin mail for ever. A message addressed to `all` never counts as fully acked (the audience is unknown), so an `ack_required` broadcast stays until `4 x R`. A message whose `created_at` is not a number or lies in the future is never deleted. When it runs: when a tool opens a mailbox (`init`, `msg`, `inbox`, `search_messages`, `ack_message`) and then at most once per hour per mailbox; the time of the last pass is stored in the mailbox (`mail_meta` table), so agents sharing the team mailbox do not all prune. A prune never fails a tool call: on any error (locked, damaged database) the mailbox is left as it was and the server tries again after a few minutes. Deleted space is given back to the file system (incremental vacuum; a database from before 2.1.0 is rebuilt once). Imported legacy `.mail/*.json` files older than the retention are deleted right after the import. Limit: a system clock that jumps far forward looks like time passing, and deletes what is then older than the retention

### Status & Discovery
- `status(include_agents?, include_bv?)` → workspace overview
  - Find teammates: `status(include_agents=true)`
  - Check bv: `status(include_bv=true)`

### Maintenance
- `sync(accept?, digest?)` → `{ok, results}` — Sync DB and JSONL (`br sync` flush + import). A flush br refuses names the rows only the JSONL has (`ids`, e.g. an id renamed in the JSONL): the village never forces or merges, a person reads `git diff` first. **This is the only road a JSONL change takes into the database**: every `br` write the server runs carries `--no-auto-import` (br would otherwise import a newer JSONL before any write, and change an owner), and `init` does the first import
  - The import is refused when the JSONL would change the assignee or status of an issue somebody holds (judged by its effect: br imports the JSONL into a private copy of the database first, and the held rows are compared before and after, templates and tombstones included; how br matches a row is not modelled). Reply: `{"ok":0,"results":[…,{"ok":false,"cmd":"sync --import-only","err":"…","ids":[…],"digest":"<64 hex>"}]}`: the refusal is the import step inside `results`, with the ids. Nothing was imported; until the JSONL is imported or reverted br answers `SYNC_CONFLICT` to reads
  - After you reviewed the JSONL (`git diff`): `sync(accept=["br-1", …], digest="<64 hex>")` imports it. The refused `sync()` reply carries the `digest` (sha256 of the JSONL bytes and the history file the check judged, `results[].digest`): read the diff after that refusal, then send the digest back. `accept` and `digest` go together (either alone is `-32602`). It must name every changed id (1-100; more than 100 issues need `br sync --import-only` by hand after review). The import reads exactly the bytes the digest names. When a claimed issue would change and the file is not the one the digest names (it changed after your review), the import is refused again with its new digest and nothing is imported; when no claimed issue would change, the import is an ordinary `sync()` and the digest is not compared. The digest covers the file br reads (`.beads/issues.jsonl`, or the file `metadata.json` names as `jsonl_export`) and the `issues.history.jsonl` next to it: review both, `git diff` shows only tracked files. Refused for an agent that holds a claim of its own: use an agent with none (a reviewer, `init(leader=true)`). This is advisory, like `leader`: `br sync --import-only` by hand always works
- `cleanup(days?, issues?)` → `{ok, days, context_pruned, mail_pruned, locks_expired, cleaned, hint}` (a refused workspace adds `error` and the `BEADS_DIR` hint; `mail_error` when a mailbox could not be pruned) — Prune stored output and mail (workspace and team mailbox) older than `days` (default 2) and expired file locks. `mail_pruned` counts deleted messages. Mail follows the same rule as the automatic cleanup (below) with `days` as the retention; `days=0` deletes all mail, unacked or not. It works even when `BEADS_MAIL_RETENTION_DAYS=0`. Closed issues are deleted only with `issues=true` (needs `days>=1`; a recoverable soft delete). Does not repair or sync
- `doctor(verbose?, repair?)` → health report — Check only by default. `repair=true` runs `br doctor --repair` (rebuilds a missing or damaged database from the JSONL file, up to 120 s)

### Dashboard & Graph (requires bv binary)
- `village_tui(recipe?)` — Launch TUI dashboard for human monitoring
- `bv_insights()` — Bottlenecks, keystones, cycles, PageRank
- `bv_plan()` — Parallel execution tracks
- `bv_priority(limit?)` — Priority recommendations
- `bv_diff(since?, as_of?)` — Compare issue changes between revisions
- `bv` is found on `PATH`, at `BEADS_BV=/abs/path/to/bv`, or in `$GOPATH/bin`, `~/go/bin` or `/usr/local/bin` (each under the same trust rule), outside the repo. It is never downloaded, and a `bv` inside the workspace or the CWD is never run (the one program rule below). The bv tools refuse a workspace br refuses (`UNSAFE_WORKSPACE`)
- **Programs come from trusted `PATH` directories only.** `br`, `bv`, `python3` and terminal emulators are looked up in the `PATH` directories that are absolute, are not a `node_modules/.bin` (npx puts `<cwd>/node_modules/.bin` first), and are not inside the CWD or the workspace (symlinks resolved; `$HOME` itself excepted). One rule in `beads_village/programs.py` and `bin/lib/exec.js`, tested against `tests/trusted_dirs_table.json`. A program you installed under the project folder is not found: install it elsewhere

### Extra br Tools
- `search(query, status?, label?, limit?)` — Full-text issue search
- `stale(days?, status?)` — Find stale issues (default: 30 days)
- `changelog(since?, since_tag?)` — Generate changelog from closed issues
- `graph(issue?, all?, compact?)` — Visualize dependency graph
- `defer(ids, until?)` — Schedule issues for later (`ids` is a list of 1-50 issue ids; `until` is a time such as `+1h`, `tomorrow` or `2026-01-15`)
- `undefer(ids)` — Make deferred issues ready again
  - `defer` and `undefer` are owner-only like `update`: if any id is claimed by another agent (`code: NOT_OWNER`) nothing is deferred. Unassigned issues stay open to everyone

### Context saving
- Results over 4 KB are stored, not returned: you get `{stored, matches, titles}`. Pass `intent="what you need"` to any tool to pick the best chunks, `full=true` for everything
- `find(query, ref?, seq?, limit?)` — search stored output; `ref`+`seq` fetches one chunk. Only your own stored output is visible. A reply is capped at about 3.3 KB, so you may get fewer than `limit` hits, with `cut` saying how many were left out
- `resume()` — ≤2 KB: current task, acceptance left, last note, locks, unread, recent errors. Call after compaction or a restart
- `batch(ops, queries)` — gather and ask in one call; only matching chunks return
- `status(include_stats=true)` — bytes raw vs sent per tool
- Limits: one output is indexed up to 1 MiB (the last chunk reads `[truncated]`; `full=true` still returns everything), 16 MiB in total, 2000 outputs, 7 days. The db file is capped as well (40 MiB of pages, WAL cut back to 4 MiB; oldest outputs go first). If the store cannot be used safely, a big result comes back as `{warning, bytes, head, hint}` (first 2.4 KB) instead of whole: use `full=true`
- `intent` and `full` are accepted by every tool except `find` and `resume`, but not inside `batch` ops. `full` must be the JSON boolean `true`, not the string `"true"`

**Tool count**: 34 (bv_* hidden when `bv` is not installed)

**Guides (MCP resources)**: `beads://workflow/overview`, `beads://workflow/task-creation`, `beads://workflow/coordination`

---

## Argument rules

Every call is checked against the tool's schema before it runs. A bad call returns `isError` with `{"error":"invalid arguments: ...","code":-32602}`, never echoes your value, and changes nothing.

| Rule | Detail |
|------|--------|
| Unknown arguments | Rejected. A misspelled name is an error, not ignored |
| Types | Strict. `full="false"` is not a boolean. `tags`, `ac`, `ids`, `paths`, `queries` must be lists, not a bare string. Integers may be sent as `"10"` or `5.0`. `null` means "not given" |
| Ranges | Out of range is an error, never clamped: `ttl` 1-3600, `pri` 0-4, `ls.limit` 1-1000 (`ls` returns at most 50), `ls.offset` 0-1000000, `days` 0-3650 |
| Issue ids | Letters, digits, `.` `_` `-`, at most 64, no `..`, no leading `-` (`br-42`, `proj.7`) |
| Team, agent, role names | Same characters (agent ids also allow `@` and `+`). `all` is not a valid agent id |
| Text | At most the schema's length; no NUL bytes; titles and search queries must not start with `-` |
| Lists | `ids` 1-50, `tags` at most 20 (no `,` in a tag), `ac` and `check` at most 50, `paths` 1-50, `batch.ops` 1-20 |

Fix the argument and call again. Nothing was partly applied.

---

## Environment variables

Set by the MCP client in the server's environment. They are read once at start.

| Variable | Default | Meaning |
|----------|---------|---------|
| `BEADS_AGENT` | `agent-<pid>` | Agent id. Must match the id rules above; an invalid value stops the server at start. Keep it stable to keep ownership across restarts |
| `BEADS_WS` | current directory | Workspace the server starts in |
| `BEADS_TEAM` | `default` | Team name. An invalid value falls back to `default` with a warning on stderr |
| `BEADS_ALLOWED_WS` | none | Extra workspace roots `init(ws=...)` may use, separated by `:` (`;` on Windows) |
| `BEADS_ALLOW_ANY_WS` | off | `1` lets `init(ws=...)` use any existing directory. Escape hatch for multi-workspace setups |
| `BEADS_VILLAGE_BASE` | `~/.beads-village` | Where team data lives. Must not be a symlink |
| `BEADS_MAIL_RETENTION_DAYS` | `14` | Days to keep mail (workspace and team mailbox). Integer 1-3650; `0` turns automatic mail cleanup off. An invalid value falls back to `14` with a warning on stderr |
| `BEADS_BV` | none | Absolute path to a `bv` binary outside the workspace |
| `BEADS_DIR` | none | `br`'s own variable, passed through. Every `br` call gets `--db=<BEADS_DIR or workspace>/.beads/beads.db`, which nothing in the repo can override. `br` is refused if `.beads` is a symlink (unless named by `BEADS_DIR`), `beads.db` is a symlink, `.beads/redirect` is not a one-hop link to the `.beads` of another worktree of the same git repo (that case is allowed; `--db` then names the target), or `.beads/metadata.json` points outside `.beads`. The error is `UNSAFE_WORKSPACE`; set `BEADS_DIR` to the `.beads` you trust. Also refused: a `.beads/config.yaml` that sets anything but `issue_prefix`, the id length keys, `default_priority`, `default_type`, `display.color`, `sync.history_enabled`, `inherited_context.enabled` (the village sets database, actor, import/flush, locks and claim rules itself; `br_settings.py` lists every setting), a `.beads/routes.jsonl` with a route, and `metadata.json` with `deletions_retention_days` or a `backend` other than sqlite. The environment `br` sees is built: every `BD_*`, `BR_*`, `BEADS_*` (except `BEADS_DIR`) and `FSQLITE_*` variable is dropped and the safe values are set. `db:` in `.beads/config.yaml` is refused, not ignored |

---

## Issue Types and Priority

**Types**: `task` (default, general work), `bug` (broken), `feature` (new), `epic` (large with sub-tasks), `chore` (maintenance)

**Priority**: 0=critical (production down), 1=high (blocking), 2=medium (default), 3=low (nice-to-have), 4=backlog

---

## Roles and Teams

### Roles
- `fe` — Frontend (*.tsx, *.vue, *.css, src/components/)
- `be` — Backend (*.py, *.go, src/api/, src/services/)
- `mobile` — Mobile (*.swift, *.kt, android/, ios/)
- `devops` — Infrastructure (Dockerfile, *.yaml, terraform/)
- `qa` — Testing (*.test.*, *.spec.*, e2e/, tests/)

### Role-Based Filtering
Leaders create tasks with `tags=["fe"]`. Workers with `role="fe"` call `claim()` — system auto-filters to matching tags. Untagged tasks are visible to everyone.

### Teams
Teams group agents working on the same project. Created automatically on first `init(team="name")`.

A team is a separate **namespace** for team mail and the agent registry. It is **not an access boundary**: any agent can call `init(team="other")` and read or write that team's data, and all agents of one OS user share the same files. Do not put secrets in messages or rely on teams to keep agents apart. See [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md).

**Key rules**:
- Same team: agents see each other via `status(include_agents=true)`, exchange messages via `msg(global=true)`
- Different teams: separate namespaces. They do not see each other's mail or registry unless an agent switches team
- No team specified: joins `default` (all unassigned agents share this)
- Switch teams: call `init(team="other")` — scopes all messaging/discovery to new team

**Architecture**:
```
~/.beads-village/                  # 0700
├── <team-name>/
│   ├── mail/              # Team broadcasts (mail.db)
│   └── agents/
│       ├── <agent>.json   # Join record
│       └── registry/      # Liveness, one file per agent
├── .workspaces/<hash>/    # Per-workspace mail.db (outside the repo)
└── default/               # All unassigned agents
```

**Scoping**: Workspace mail (`~/.beads-village/.workspaces/<hash>/mail.db`) = this workspace only; the stored-output index (`find`) lives next to it (`context.db`). Team mail (`~/.beads-village/{team}/mail/`) = all agents in team. Both mailboxes are pruned after `BEADS_MAIL_RETENTION_DAYS` (default 14, see Mail retention). Directories are created 0700 and files 0600; a symlink in place of one of these directories is refused. Older workspace mail kept in `<workspace>/.mail/*.db` is not read or migrated.

Files that come from the repo (`.mail/*.json`, `.reservations/*.json`, `.beads-village/agents.json`) are treated as untrusted. Liveness data read from them is advisory and never decides who owns an issue. Stored tool output (`find`) lives in `~/.beads-village/.workspaces/<hash>/context.db`, outside the repo, so a repo cannot ship a database for the server to open.

---

## Workflow Patterns

### Standard Task
```python
init()
claim()  # → {"id":"br-42", "t":"Add login", "p":1, "s":"in_progress"}
reserve(paths=["src/auth.py"], reason="br-42", ttl=600)
[implement]
done(id="br-42", msg="Implemented login with JWT tokens")
# RESTART SESSION
```

### Side Issue Discovery
```python
# While working on br-42, find a bug
add(title="Password validation missing",
    desc="Found during br-42. No min length check.",
    typ="bug", pri=2, tags=["be"], parent="br-42")
# Continue original task
done(id="br-42", msg="Login done. Filed br-43 for validation.")
```

### File Conflict Resolution
```python
reservations()  # Check locks first
# If conflict: wait, msg() the holder, or claim() different task
# NEVER force-edit locked files
```

### Leader Assignment
```python
init(team="proj", leader=true)
add(title="Login API", tags=["be"])
add(title="Login form", tags=["fe"])
assign(id="br-15", role="mobile")  # Explicit reassign
msg(subj="Sprint started", body="Claim your tasks!", global=true, to="all")
```

### Cross-Workspace Coordination
```python
# BE agent finishes work
done(id="br-10", msg="Login API ready")
msg(subj="Auth API Ready", body="POST /auth/login returns JWT", global=true, to="all")

# FE agent picks up
inbox()  # Sees broadcast from BE
claim()  # Gets FE task
```

### Blocked Task
```python
claim()  # Get task, discover it's blocked
add(title="Need schema update", desc="br-42 blocked", typ="task", pri=1)
release()  # Free files
claim()  # Work on something else
```

---

## Error Recovery

- `workspace not found` — Check path in init()
- `invalid arguments: ...` (`-32602`) — Fix the named argument; see [Argument rules](#argument-rules)
- `br CLI not found` — Run `npx beads-village --setup` (pinned, checksum-verified), or install the pinned release: `cargo install --git https://github.com/Dicklesworthstone/beads_rust --rev ad4212f562ca59864946b8620c1361f0933ee4a8 --locked`
- `issue is claimed by another agent` on `done` or `update` — The issue is assigned to a different agent id. Your id is `BEADS_AGENT`. After a restart the default `agent-<pid>` is new: use the same `BEADS_AGENT`, or `reclaim()`
- `UNSAFE_WORKSPACE` — Something in `.beads` makes br use another database, owner or import rule (symlink, redirect, a `config.yaml` key, `routes.jsonl`, `metadata.json`). The error names it: remove it (or set `BEADS_DIR`), do not work around it
- `lock busy, try again` — Another agent holds the lock file for a moment: call again
- `tool not allowed in batch` — Call `cleanup`, `doctor`, `reclaim` on their own
- `no ready tasks` — `add()` to create or `ls()` to see all
- `file reserved by agent-X` — Wait, `msg()` agent, or work elsewhere
- `timeout` — `sync()` manually, check network

**When things break**: `doctor()` (check) → `doctor(repair=true)` only if it reports damage → `sync()` → `cleanup(days=2)` → `inbox(unread=true)`

---

## Best Practices

**Before starting**: `init()` → `inbox()` → `ls(status="ready")`

**During work**: Always `reserve()` before editing. File side-issues with `add()`. Keep TTL short (600s). Check `reservations()` before touching new files.

**On completion**: Descriptive `msg` in `done()`. Broadcast important completions with `msg(global=true, to="all")`. Restart session.

**Maintenance**: `cleanup(days=2)` every few days (stored output, mail older than 2 days and expired locks; mail is also pruned on its own after 14 days; add `issues=true` to also delete old closed issues). `doctor()` for health. Keep <200 open issues.

---

## Response Fields

- `id` — Issue ID ("br-42")
- `t` — Title
- `p` — Priority (0-4)
- `s` — Status (open/in_progress/closed)
- `f` — From (sender agent ID)
- `b` — Body text
- `ts` — Timestamp
- `ws` — Workspace path
- `team` — Team name
- `role` — Agent role
- `leader` — Is leader (bool)
- `tags` — Role tags on issue (["be","fe"])
- `global` — From team hub (bool)
- `imp` — Importance (low/normal/high)

## Security

Beads Village treats tool arguments, messages and files that come from the repo as untrusted. It does not defend against another process running as the same OS user, and teams and `leader` are not access controls. Summary and decisions: [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md).

<!-- context-mode:start -->
# context-mode — MANDATORY routing rules

You have context-mode MCP tools available. These rules are NOT optional — they protect your context window from flooding. A single unrouted command can dump 56 KB into context and waste the entire session.

## BLOCKED commands — do NOT attempt these

### curl / wget — BLOCKED
Any shell command containing `curl` or `wget` will be intercepted and blocked by the context-mode plugin. Do NOT retry.
Instead use:
- `mcp__context-mode__ctx_fetch_and_index(url, source)` to fetch and index web pages
- `mcp__context-mode__ctx_execute(language: "javascript", code: "const r = await fetch(...)")` to run HTTP calls in sandbox

### Inline HTTP — BLOCKED
Any shell command containing `fetch('http`, `requests.get(`, `requests.post(`, `http.get(`, or `http.request(` will be intercepted and blocked. Do NOT retry with shell.
Instead use:
- `mcp__context-mode__ctx_execute(language, code)` to run HTTP calls in sandbox — only stdout enters context

### Direct web fetching — BLOCKED
Do NOT use any direct URL fetching tool. Use the sandbox equivalent.
Instead use:
- `mcp__context-mode__ctx_fetch_and_index(url, source)` then `mcp__context-mode__ctx_search(queries)` to query the indexed content

## REDIRECTED tools — use sandbox equivalents

### Shell (>20 lines output)
Shell is ONLY for: `git`, `mkdir`, `rm`, `mv`, `cd`, `ls`, `npm install`, `pip install`, and other short-output commands.
For everything else, use:
- `mcp__context-mode__ctx_batch_execute(commands, queries)` — run multiple commands + search in ONE call
- `mcp__context-mode__ctx_execute(language: "shell", code: "...")` — run in sandbox, only stdout enters context

### File reading (for analysis)
If you are reading a file to **edit** it → reading is correct (edit needs content in context).
If you are reading to **analyze, explore, or summarize** → use `mcp__context-mode__ctx_execute_file(path, language, code)` instead. Only your printed summary enters context.

### grep / search (large results)
Search results can flood context. Use `mcp__context-mode__ctx_execute(language: "shell", code: "grep ...")` to run searches in sandbox. Only your printed summary enters context.

## Tool selection hierarchy

1. **GATHER**: `mcp__context-mode__ctx_batch_execute(commands, queries)` — Primary tool. Runs all commands, auto-indexes output, returns search results. ONE call replaces 30+ individual calls.
2. **FOLLOW-UP**: `mcp__context-mode__ctx_search(queries: ["q1", "q2", ...])` — Query indexed content. Pass ALL questions as array in ONE call.
3. **PROCESSING**: `mcp__context-mode__ctx_execute(language, code)` | `mcp__context-mode__ctx_execute_file(path, language, code)` — Sandbox execution. Only stdout enters context.
4. **WEB**: `mcp__context-mode__ctx_fetch_and_index(url, source)` then `mcp__context-mode__ctx_search(queries)` — Fetch, chunk, index, query. Raw HTML never enters context.
5. **INDEX**: `mcp__context-mode__ctx_index(content, source)` — Store content in FTS5 knowledge base for later search.

## Output constraints

- Keep responses under 500 words.
- Write artifacts (code, configs, PRDs) to FILES — never return them as inline text. Return only: file path + 1-line description.
- When indexing content, use descriptive source labels so others can `search(source: "label")` later.

## ctx commands

- `ctx stats` — Call the `stats` MCP tool and display the full output verbatim
- `ctx doctor` — Call the `doctor` MCP tool, run the returned shell command, display as checklist
- `ctx upgrade` — Call the `upgrade` MCP tool, run the returned shell command, display as checklist
<!-- context-mode:end -->
