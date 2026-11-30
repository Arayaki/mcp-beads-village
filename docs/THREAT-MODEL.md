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
   `--actor`. A tool argument never carries an agent id. `done`/`update` read a
   fresh `br show`, call `safety.assert_owner`, then write with
   `--if-unchanged <updated_at>`. Unassigned issues stay open to everyone.
   Taking over another agent's claim goes through `reclaim` only. The default id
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
   positionals and always appends its own `--actor`. Spike on br 0.7.6: `--`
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
9. **Never run what the repo ships.** No binary under the workspace is
   executed (`bv` comes from PATH or an explicit env var set by the client), and the launcher must not put
   the workspace first on `sys.path`.

## Residual risk

Windows paths and ACLs, NFS flock semantics, Windows reserved names
(`CON`, `NUL`) as team names, and `br` 0.8+ flag changes are not covered.
The Windows branch of `file_lock` is untested.

Known limits:

- **Stored output and mail are per agent id, and the id is self-chosen.** The
  context store and the mail databases live in `~/.beads-village/` (outside the
  repo), so a repo cannot ship one. Another same-user process can still write rows
  tagged with your agent id.
- **`assign` has no owner check.** It only adds a role label; `leader` is
  self-granted.
- **Installer trust.** The setup wizard verifies the sha256 of the pinned
  `install.sh`; that script then trusts GitHub release assets. A project `.npmrc`,
  a local `node_modules/beads-village` and pyenv/asdf shims that read
  `.python-version` from the current directory are not handled.
- **Legacy mail.** Senders of old `.mail/*.json` files are shown as
  `legacy:<file>` and are never an agent id.
