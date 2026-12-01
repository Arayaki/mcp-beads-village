# Changelog

All notable changes to `beads-village`. The last npm release before 2.0.0 was 1.6.4; 1.6.5 (2026-11-29) was never published, so everything since 1.6.4 is in 2.0.0. The repository and the package `author`/`repository` moved from LNS2905 to Arayaki/mcp-beads-village. Notes for 1.x are in the [Changelog section of the README at v2.0.0](https://github.com/Arayaki/mcp-beads-village/blob/v2.0.0/README.md#changelog).

## 2.1.0 - 2026-12-01

### Added

- **Automatic mail cleanup.** Mail is deleted after 14 days from both mailboxes (workspace `mail.db` and team mail),
  together with its receipts, recipient rows and search entry. It runs when a tool opens a mailbox (`init`, `msg`,
  `inbox`, `search_messages`, `ack_message`) and then at most once an hour per mailbox; the time of the last pass is
  stored in the mailbox (new `mail_meta` table), so agents that share the team mailbox do not all prune. A prune
  never fails a tool call. Freed space goes back to the file system.
- `BEADS_MAIL_RETENTION_DAYS`: days to keep mail (default `14`, integer 1-3650, `0` turns automatic cleanup off, an
  invalid value falls back to `14` with a warning on stderr). Read once at start.
- A message with `ack_required=true` that a named recipient has not acked is kept past the retention, up to four times
  the retention (56 days by default), then deleted. A broadcast to `all` counts as not acked until then.

### Changed

- `cleanup(days)` also prunes mail older than `days` from both mailboxes and reports `mail_pruned` (and `mail_error`
  if a mailbox could not be pruned). It uses the same rule, with `days` as the retention. The default `days=2` therefore
  deletes mail older than two days; `days=0` deletes all mail.
- A new mailbox database is created with incremental vacuum; an older one is rebuilt once, on the first prune that
  deletes something.
- Legacy `.mail/*.json` files older than the retention are deleted right after they are imported.

### Fixed

- Opening a mailbox no longer opens and closes the database files again after SQLite has connected (it now tightens
  their permissions by path). Closing a file descriptor on a database file drops the POSIX locks SQLite holds, so when
  several agents opened one shared mailbox while another agent was writing to it, the others could fail with
  `locking protocol` after about 10 seconds.

## 2.0.1 - 2026-12-01

Docs only. The README is rewritten for 2.0.0 (core loop, quick start, tool table, concepts, environment variables,
security, upgrade notes) and the CHANGELOG intro is corrected. No code or behaviour change. 2.0.1 exists so that the
npm package page shows the new README.

## 2.0.0

2.0.0 is a major release: `br` is the only backend, every tool argument is checked, and the server treats the repo,
its files, its environment and other agents as untrusted input. Read **Breaking changes** before you upgrade.

### Breaking changes

- **Only `br` ([beads_rust](https://github.com/Dicklesworthstone/beads_rust)) is supported.** The `bd` (Go) backend and
  `BEADS_BACKEND` are removed. The pinned `br` is 0.7.6; `npx beads-village --setup` installs it from a
  checksum-verified installer after asking.
- **Python 3.10+** (was 3.8+). `textual` is bounded to `>=0.40.0,<9`.
- **Strict arguments.** Every tool rejects an unknown argument, a wrong type, a bad id/team/agent/role name or an
  out-of-range value with `-32602` and runs nothing. Nothing is clamped (`ttl` 1-3600, `pri` 0-4, `ls.limit` 1-1000,
  `days` 0-3650; `ls` then returns at most 50 rows per call). An unknown tool is `-32602` too. See "Argument rules" in `AGENTS.md`.
- **Lock patterns.** A `reserve` pattern must start at a literal directory (`src/**`, `src/**/*.py`) or be one
  top-level name or glob (`README.md`, `*.md`). `.`, `**`, `**/*.py`, `**/x.py`, `*/x` and every other pattern that can
  match in any top-level directory are refused ("whole workspace"). Limits: 50 paths per call, 100 active locks per
  agent, `ttl` at most 3600 s.
- **Owner-only writes.** `update`, `done`, `defer` and `undefer` work only on an issue assigned to your agent id or
  unassigned (refused with "issue is claimed by another agent", `code: NOT_OWNER`, otherwise); `assign` needs the issue to be unassigned or yours. The check is made once, in
  `BeadsBackend.run`, from a fresh `br show`. `done` releases only your own locks. Your id is `BEADS_AGENT`
  (default `agent-<pid>`, which changes on every restart: use `reclaim()` or a stable `BEADS_AGENT` to resume a claim).
- **`doctor()` only checks.** Repair is `doctor(repair=true)` (runs `br doctor --repair`).
- **`cleanup(days)`** used to run `br doctor --repair` (`days` was ignored; the dropped `bd` backend ran `admin cleanup`).
  It now prunes stored output and expired locks; closed issues are deleted only with `issues=true` (needs `days>=1`; a soft delete).
- **Runtime data moved out of the repo.** The workspace mail database (`mail.db`) and the stored-output index
  (`context.db`) now live in `~/.beads-village/.workspaces/<hash>/` (`BEADS_VILLAGE_BASE` changes the base). Old local
  mail in `<workspace>/.mail/*.db` is not migrated and is not read. The agent registry is at
  `~/.beads-village/<team>/agents/registry/`; `.beads-village/agents.json` in a repo is display-only.
- **`sync` is the only road a JSONL change takes into the database.** Every `br` write is sent with `--no-auto-import`
  (plus `--no-auto-flush`, followed by a guarded export). A JSONL change nobody imported (a `git pull`) makes reads and
  writes answer `SYNC_CONFLICT` with a hint until `sync()` imports it. `sync()` refuses an import that would change the
  assignee, status or template flag of a claimed issue (`NOT_OWNER`, with the `ids`). After a person has read
  `git diff .beads/issues.jsonl`, `sync(accept=[ids], digest=<digest>)` imports exactly those ids from exactly the bytes
  the digest names: the refusal carries the digest (sha256 of the JSONL and history bytes it judged), `accept` and
  `digest` go together (`-32602` if one is missing). When a claimed issue would change and the file differs from the
  one the digest names, the import is refused again with the new digest.
  An agent that holds a claim cannot accept. This is advisory, like `leader`: a process of the same user can run
  `br sync --import-only`.
- **`init(ws=)`** must be a directory inside the workspace the server started in or a root in `BEADS_ALLOWED_WS`
  (`BEADS_ALLOW_ANY_WS=1` allows any). `init` changes nothing when any step fails. An invalid `BEADS_AGENT` stops the
  server at start. Team names, role names and agent ids are pattern-checked; `all` is not an agent id.
- **Workspaces `br` could be redirected from are refused (`UNSAFE_WORKSPACE`).** Every `br` call is pinned with
  `--db=<workspace or BEADS_DIR>/.beads/beads.db`. A symlinked `.beads` or `beads.db`, `routes.jsonl`, a `.beads/config.yaml`
  key other than the few harmless ones (`issue_prefix` or `prefix`, the id-length keys, `default_priority`,
  `default_type`, `display.color`, `sync.history_enabled` or `no_history`, `inherited_context.enabled`), a `metadata.json` that points outside `.beads`,
  and a `.beads/redirect` to anything but the `.beads` of another worktree of the same git repo make the workspace
  unsafe. Set `BEADS_DIR` to the `.beads` you trust. `br` never sees an inherited `BD_*`, `BR_*`, `BEADS_*` (except
  `BEADS_DIR`) or `FSQLITE_*` setting.
- **Programs are found in trusted places only.** `br`, `bv`, `python3` and terminal emulators come from absolute `PATH`
  directories outside the workspace and the current directory and not under `node_modules/.bin`. `bv` is never
  downloaded; it comes from `BEADS_BV`, `PATH`, `$GOPATH/bin`, `~/go/bin` or `/usr/local/bin`, each under the same rule. A program you installed inside the project folder is not found; the
  error names the directory.
- **`batch`** (new) refuses `batch`, `village_tui`, `cleanup`, `doctor` and `reclaim`, allows 1-20 ops and at most 10
  write ops per call.
- **Messaging.** `msg(to=, cc=)` need valid agent ids or `to="all"`. Read and ack state is kept per agent (a broadcast
  is unread for each agent). `search_messages` returns only messages addressed to you or `all`, or sent by you.
  `ack_message(id)` answers `ambiguous` when the id exists in both mailboxes: call again with `global`.
- **Installer.** `--setup` never pipes a remote script into a shell, asks before each install and each file it writes,
  backs up an existing config (`<file>.bak-<timestamp>`), writes atomically, refuses to write through a symlink that
  leaves the project, and writes MCP entries that pin `beads-village@<version>`. The launcher keeps the current
  directory off Python's import path.

### Security

A security audit of the 1.6.x code (62 findings, ids A-E) and the review rounds after it (R6 to R20) are fixed. The
attacker model and the decisions are in [docs/THREAT-MODEL.md](https://github.com/Arayaki/mcp-beads-village/blob/main/docs/THREAT-MODEL.md); teams and `leader` are not
access controls, and the server does not defend against another process of the same OS user. By area:

- **Paths, locks, ownership.** Validated, symlink-resolved paths; linear-time glob matching with a cost bound; forged
  lock files skipped; a lock flood is cleared (expired and orphaned files removed) and its biggest holders are named;
  one cross-platform lock primitive; `done` and `release` touch only your own locks; owner check at the one `br` write sink.
- **Command execution and arguments.** One argv builder for `br` and `bv` (`--` before user values, flags from a
  grammar, `--actor` always the server's agent id); no value can start with `-`, hold NUL or a newline; the dashboard
  gets validated ids and a trusted working directory.
- **The `br` settings surface.** `br_settings.py` lists every file and variable `br` 0.7.6 reads, and each is pinned or
  refused; the sync import is judged by its effect: the import runs on a private copy of the database against a snapshot
  of the JSONL, every held issue is compared before and after, and the real import reads the same snapshot bytes. A
  change to a claimed issue is refused until a person reviews it.
- **Trust, mail, registry.** Per-agent registry files written atomically and privately, never trusted from the repo;
  mail directories are private and not followed through symlinks; the dashboard shows agent text literally.
- **Protocol and store.** JSON-RPC: parse errors `-32700`, lines over 8 MiB `-32600`, a crash in a handler `-32603`, and
  the server survives every bad request. The stored-output index is private, schema-checked and size-capped (1 MiB per
  output, 16 MiB total, 40 MiB db file, 4 MiB WAL); only your own stored output is searchable.
- **Supply chain.** `br` install is pinned and checksum-verified; no unprompted remote script; no author paths or
  runtime data tracked in git (`.beads-village/agents.json`, `.beads/.br_history/`); `textual` bounded.
- The test suite grew to more than 2200 tests, including a regression test for every fixed finding.

### Added

- **New tools:** `batch` (several tools in one call), `find` (search stored output), `resume` (a 2 KB state block after
  a restart), `update` (plan, notes, acceptance ticks), `reclaim` (list stale claims, take over an abandoned one). 34
  tools in all (`bv_*` are hidden when `bv` is not installed).
- **Atomic claims.** `claim()` uses `br update --claim`, ranks ready work with `br scheduler` (falls back to
  `br ready`), and moves to the next candidate when it loses a race. Writes record the agent as `--actor`.
- **Acceptance criteria.** `add(ac=[...])`, `update(check=[...], ac=[...])`; `done()` refuses while items are unticked
  (`force=true` skips only that check).
- **Context saving.** A tool result over 4 KB is stored in a local SQLite FTS5 index and the best-matching chunks come
  back (`intent=`), with `find(query, ref)` for the rest and `full=true` to bypass; `batch(queries=)`; `status(include_stats=true)`.
- **MCP.** Dual-era protocol: `2026-07-28` (per-request `_meta`, `server/discover`) and `2025-11-25`, `2025-06-18`,
  `2025-03-26`, `2024-11-05` through `initialize` (the client's version is echoed). Tool results carry
  `structuredContent`; core tools declare `outputSchema`; tool errors set `isError`. `serverInfo.version` and the tool
  count come from the code. Workflow guides are MCP resources: `beads://workflow/overview`, `/task-creation`,
  `/coordination`.
- **Locks.** `reserve` takes directories and globs (`*`, `**`, `?`), overlapping patterns conflict, check and write run
  under one cross-process lock; the reply names a glob that matched a directory name only.
- **Write tools** (`add`, `claim`, `update`, `done`, `assign`, `reclaim`, `defer`, `undefer`) answer `warn` when a pull
  stopped the JSONL export. When `br` refuses a flush, `sync()` names the ids of the rows only the JSONL has. The server
  never passes `--force`.
- **Smaller:** `inbox()` hides own, duplicate and low-importance notices (`all=true` shows them); `doctor()` returns a
  short summary (`verbose=true` for the full report); `sync()` returns counts; `ls()` pages in `br`; `init` in a git worktree whose `.beads/redirect` points at the main checkout's `.beads` works; the agent
  heartbeat refreshes on every call.

### Fixed

- `init` on `br` no longer falls through to a parent `.beads/` (for example `~/.beads`): the database is pinned to the workspace.
- `init` no longer hides a real error that happens to contain the word "already".
- `claim()` role filtering works: `br` returns role tags as `labels`, not `tags`.
- `defer(until=)` passes `br`'s `--until`.
- `ls(status=open|closed|in_progress|all)` returned no rows on 1.6.4 with `br` 0.7.6; it returns the issues now.
- `br` 0.7's JSON output is read (1.6.4 expected the older shape).
- `reserve` replies carry an `errors` list (`{path, error}`) for a refused pattern; `village_tui` takes a `recipe` argument.

### Performance

- `doctor()` output went from about 20 KB to 0.3 KB.
  The import check costs a copy of the database and a second import per `sync()` (about twice the time; a database of
  tens of thousands of issues can pass the 30 s limit, and `sync()` then refuses).
