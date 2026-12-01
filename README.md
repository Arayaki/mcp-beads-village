# Beads Village

[![npm version](https://img.shields.io/npm/v/beads-village.svg)](https://www.npmjs.com/package/beads-village)
[![license](https://img.shields.io/npm/l/beads-village.svg)](https://github.com/Arayaki/mcp-beads-village/blob/main/LICENSE)
[![node](https://img.shields.io/node/v/beads-village.svg)](https://www.npmjs.com/package/beads-village)

An MCP server that lets several AI agents work in one repository without stepping on each other.
It gives each agent a shared task queue, advisory file locks and a mailbox.

Tasks are stored by [`br`](https://github.com/Dicklesworthstone/beads_rust) (beads_rust), a local issue tracker that keeps its data in `.beads/` inside your repo.
Locks and messages are built in. No external server is needed.

It is for people who run more than one coding agent (Claude Code, OpenCode, or any MCP client) on the same codebase.

## The core loop

```text
init  ->  claim  ->  reserve  ->  work  ->  done
```

| Step | Call | What happens |
|------|------|--------------|
| 1 | `init()` | Join the workspace. Always first. |
| 2 | `claim()` | Take the best ready task. Atomic: two agents never get the same one. |
| 3 | `reserve(paths=[...])` | Lock the files you will edit. |
| 4 | work | Edit, test, commit. Use `update()` for plan and notes. |
| 5 | `done(id, msg)` | Close the task and free your locks. Then start a fresh session. |

Details for agents: [AGENTS.md](https://github.com/Arayaki/mcp-beads-village/blob/main/AGENTS.md) (full) and [AGENTS-LITE.md](https://github.com/Arayaki/mcp-beads-village/blob/main/AGENTS-LITE.md) (short).

## Quick start

### Requirements

| Need | Version |
|------|---------|
| Python | 3.10+, on `PATH` (outside the project folder) |
| Node.js | 16+ (only to run it with `npx`) |
| git | any recent version (the setup wizard checks for it) |
| `br` | 0.7.6 (pinned). The wizard can install it for you. |
| `bv` | optional, only for the `bv_*` graph tools |

### Install with the setup wizard

```bash
npx beads-village@2.1.0 --setup
```

The wizard asks before it installs or writes anything. `--yes` (or `-y`) answers every question with its "go ahead" choice.

It does these steps:

1. Checks for `git`. Offers to install `br` 0.7.6 from a checksum-verified installer (default: skip).
2. Asks which client to configure: **Claude Code** or **OpenCode**. Asks for project or global scope.
3. Writes the MCP entry, pinned to this version. An existing config is backed up first (`<file>.bak-<timestamp>`).
4. Copies the `beads-village` workflow skill to `~/.claude/skills/` or `~/.config/opencode/skills/`.
5. Offers to install `textual`, which the dashboard needs (default: no).
6. In project scope, runs `br init` if the project has no `.beads/` yet.

Upgrading means running `--setup` again, because the entry is pinned to a version.

### Configure by hand

Pin the version you reviewed. A bare `npx beads-village` runs whatever is newest on npm.

**Claude Code**, project scope (`.mcp.json` in the project root):

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["-y", "beads-village@2.1.0"],
      "env": { "BEADS_AGENT": "claude-code" }
    }
  }
}
```

Or with the CLI:

```bash
claude mcp add -e BEADS_AGENT=claude-code -s project beads-village -- npx -y beads-village@2.1.0
```

**OpenCode** (`~/.config/opencode/config.json`):

```json
{
  "mcp": {
    "beads-village": {
      "type": "local",
      "command": ["npx", "-y", "beads-village@2.1.0"],
      "environment": { "BEADS_AGENT": "opencode" }
    }
  }
}
```

Other clients (Claude Desktop, Cursor, Copilot, Cline, Zed and more): [docs/SETUP.md](https://github.com/Arayaki/mcp-beads-village/blob/main/docs/SETUP.md).

<details>
<summary>Install <code>br</code> by hand</summary>

Download the installer to a private folder, check its hash, then run it. Nothing is piped into a shell.

```bash
d=$(mktemp -d)
curl -fsSL -o "$d/install.sh" https://raw.githubusercontent.com/Dicklesworthstone/beads_rust/ad4212f562ca59864946b8620c1361f0933ee4a8/install.sh
echo "702b654f0740d648c9bbe9ae71f551e206fbdf223e25caa58aee00ec03c1ab9f  $d/install.sh" | sha256sum -c -   # macOS: shasum -a 256 -c -
bash "$d/install.sh" --version v0.7.6 --no-gum --skip-skills
```

Or build the same commit with Rust (works on Windows too):

```bash
cargo install --git https://github.com/Dicklesworthstone/beads_rust.git --rev ad4212f562ca59864946b8620c1361f0933ee4a8 --locked
```

</details>

### Give each agent its own id

Your agent id is `BEADS_AGENT` (default `agent-<pid>`, which changes on every restart). An issue belongs to the id that claimed it, so set a stable `BEADS_AGENT` per agent, or use `reclaim()` to take over an abandoned claim.

## Tools

34 tools. Every tool rejects unknown arguments, wrong types and out-of-range values with error `-32602` and runs nothing. All tools except `find` and `resume` also accept `intent` and `full` (see [Context saving](#context-saving)).

| Area | Tools |
|------|-------|
| Session | `init(ws?, team?, role?, leader?)`, `claim()`, `reclaim(id?)`, `update(id?, plan?, note?, check?, ac?)`, `done(id, msg?, force?)`, `resume()` |
| Issues | `add(title, desc?, typ?, pri?, tags?, parent?, deps?, ac?)`, `assign(id, role, notify?)`, `ls(status?, limit?, offset?)`, `show(id)`, `search(query, status?, label?, limit?)`, `stale(days?, status?)`, `changelog(since?, since_tag?)`, `graph(issue?, all?, compact?)`, `defer(ids, until?)`, `undefer(ids)` |
| File locks | `reserve(paths, reason?, ttl?, mode?, region?)`, `release(paths?)`, `reservations()` |
| Messaging | `msg(subj, body?, to?, global?, cc?, thread?, ack_required?, importance?)`, `inbox(n?, unread?, global?, thread?, all?)`, `search_messages(query, status?, limit?)`, `ack_message(id, global?)` |
| Status and upkeep | `status(include_agents?, include_stats?, include_bv?)`, `sync(accept?, digest?)`, `cleanup(days?, issues?)`, `doctor(verbose?, repair?)` |
| Batching and output | `batch(ops, queries?, stop_on_error?, max_chars?)`, `find(query?, ref?, seq?, limit?)` |
| Dashboard | `village_tui(recipe?)`. Needs `textual` and a terminal emulator. |
| Optional, need `bv` | `bv_insights()`, `bv_plan()`, `bv_priority(limit?)`, `bv_diff(since?, as_of?)`. Hidden when `bv` is not installed. |

Full argument tables, limits and error codes: [AGENTS.md](https://github.com/Arayaki/mcp-beads-village/blob/main/AGENTS.md#tools-reference).

Example calls:

```python
init(team="proj", role="be")
claim()
reserve(paths=["src/auth/**/*.py"], reason="br-42", ttl=600)
update(id="br-42", plan="JWT login, then tests")
done(id="br-42", msg="Login API done")
msg(subj="Auth API ready", body="POST /auth/login", global=true, to="all")
```

## Key concepts

### Issues, claims and the owner rule

- An issue has a type (`task`, `bug`, `feature`, `epic`, `chore`) and a priority from 0 (critical) to 4 (backlog). The default priority is 2.
- `claim()` assigns the best ready task to your agent id. It uses `br`'s scheduler and moves to the next candidate if another agent wins the race.
- The owner is the `br` assignee. `update`, `done`, `defer` and `undefer` work only on issues that are yours or unassigned. Otherwise they fail with `NOT_OWNER`. `assign` needs an issue that is unassigned or yours.
- The check runs in one place, `BeadsBackend.run`, from a fresh `br show`, so no tool can skip it.
- `add(ac=[...])` sets acceptance criteria. `done()` refuses while items are unticked. `force=true` skips only that check.
- Tags are role labels (`fe`, `be`, `mobile`, `devops`, `qa`, or your own). With `init(role="fe")`, `claim()` takes only tasks tagged `fe` or untagged.

### File reservations

`reserve` takes files, directories and globs (`*`, `**`, `?`). Locks are advisory: they stop agents that call `reserve`, not other programs.

| Pattern | Allowed |
|---------|---------|
| `src/auth.py`, `src`, `src/**`, `src/**/*.py` | yes |
| `README.md`, `*.md` (one top-level name or glob) | yes |
| `**/*.py`, `**`, `*/x`, `.` | no, refused as "whole workspace" |

A pattern must start at a literal directory. Use `src/**/*.py`, not `**/*.py`.

- Limits: 1-50 paths per call, `ttl` 1-3600 seconds (default 600), 100 active locks per agent.
- Overlapping patterns conflict. A directory lock conflicts with a glob that can match inside it.
- `mode="shared"` allows concurrent holders. `region` is a free-text hint about what you edit.
- `done` frees your locks. `release()` frees them without closing a task.
- Lock files live in `.reservations/` in the workspace. Keep that folder out of git.

### Messaging

`msg` sends a note to one agent (`to="agent-id"`) or everyone (`to="all"`). Without `global=true` it stays in the workspace mailbox. With it, it goes to the team mailbox, which all workspaces of the team share. Read and ack state is kept per agent, so a broadcast is unread for each agent until that agent reads it. `search_messages` covers only messages you can read.

Mail is cleaned up on its own. Messages older than 14 days are deleted from both mailboxes (change it with `BEADS_MAIL_RETENTION_DAYS`, `0` turns it off). The server prunes a mailbox when it opens it and then at most once an hour. A message sent with `ack_required=true` stays until every named recipient has acked it, but never longer than four times the retention (56 days by default). A broadcast to `all` counts as not acked, because nobody knows who "everybody" is. `cleanup(days)` prunes mail the same way, with `days` as the retention.

### Teams

`init(team="proj")` puts agents in a namespace for team mail and agent discovery (`status(include_agents=true)`). Agents with no team share `default`. **A team is not a security boundary.** Any agent can switch teams, and `leader=true` is a label you give yourself.

### Syncing with git

`br` keeps issues in `.beads/issues.jsonl` so they travel with git. After a `git pull` changes that file, reads and writes answer `SYNC_CONFLICT` until you call `sync()`.

`sync()` refuses an import that would change a claimed issue. The refusal names the ids and carries a `digest` of the file it judged. After a person has read `git diff .beads/issues.jsonl`, `sync(accept=["br-1"], digest="<digest from the refusal>")` imports exactly those ids from exactly those bytes. `accept` and `digest` must go together. The digest is compared only if a claimed issue would change; if it would and the file changed since, the import is refused again with a new digest. An agent that holds a claim cannot accept.

Write tools (`add`, `claim`, `update`, `done`, `assign`, `reclaim`, `defer`, `undefer`) answer `warn` when a pull stopped the export. The issue is saved. Call `sync()` before you end the session.

### Context saving

A tool result over 4 KB is not sent back whole. It goes to a local search index and you get a short summary with the matching chunks.

- `intent="what I need"` on any tool picks the best chunks.
- `full=true` returns everything.
- `find(query)` searches your stored output. `find(query, ref, seq)` fetches one chunk.
- `resume()` returns a 2 KB "where was I": current task, acceptance left, plan, locks, unread mail. Call it after a restart.
- `batch(ops=[...], queries=[...])` runs up to 20 tools in one call (at most 10 writes) and returns only the matching chunks.

## Environment variables

Read once when the server starts. Set them in the MCP client config.

| Variable | Default | Meaning |
|----------|---------|---------|
| `BEADS_AGENT` | `agent-<pid>` | Agent id and `br` owner name. Keep it stable to keep your claims. An invalid value stops the server. |
| `BEADS_WS` | current directory | Workspace the server starts in. |
| `BEADS_TEAM` | `default` | Team name. |
| `BEADS_ALLOWED_WS` | none | Extra roots that `init(ws=...)` may use, separated by `:` (`;` on Windows). |
| `BEADS_ALLOW_ANY_WS` | off | `1` lets `init(ws=...)` use any existing directory. |
| `BEADS_VILLAGE_BASE` | `~/.beads-village` | Where team data lives. Must not be a symlink. |
| `BEADS_MAIL_RETENTION_DAYS` | `14` | Days to keep mail in the workspace and team mailboxes. An integer 1-3650; `0` turns automatic cleanup off. An invalid value falls back to `14` with a warning on stderr. |
| `BEADS_BV` | none | Absolute path of a `bv` binary outside the workspace. |
| `BEADS_DIR` | none | `br`'s own variable. Names the `.beads` you trust when the workspace one is refused (`UNSAFE_WORKSPACE`). |

By default `init(ws=...)` must stay inside the workspace the server started in. Other `BD_*`, `BR_*`, `BEADS_*` and `FSQLITE_*` variables are not passed to `br`. Full details: [AGENTS.md](https://github.com/Arayaki/mcp-beads-village/blob/main/AGENTS.md#environment-variables).

## Security

All agents of one OS user share the workspace, `~/.beads-village/` and the `br` database. Beads Village defends against a confused or prompt-injected agent, hostile files in a cloned repo, and hostile message text. It does **not** defend against another process of the same user. Locks are advisory, and teams, `leader` and `BEADS_AGENT` are labels, not access controls. Do not put secrets in messages.

Main guards: strict argument checks, owner rule on every `br` write, a workspace refused when its `.beads` could redirect `br`, programs (`br`, `bv`, Python) taken only from trusted `PATH` folders, and private data folders outside the repo.

Attackers, decisions and known limits: [docs/THREAT-MODEL.md](https://github.com/Arayaki/mcp-beads-village/blob/main/docs/THREAT-MODEL.md).

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `br` not found | Run `npx beads-village@2.1.0 --setup`, or install it by hand (above). |
| Server does not start | Check Python 3.10+ and Node 16+ on `PATH`. A Python inside the project or `node_modules/.bin` is ignored. |
| `invalid arguments` (`-32602`) | Fix the named argument and call again. |
| `issue is claimed by another agent` | Your agent id changed. Reuse the old `BEADS_AGENT`, or call `reclaim()`. |
| `UNSAFE_WORKSPACE` | Something in `.beads` could redirect `br` (a symlink, a redirect, a config key). Remove it, or set `BEADS_DIR`. |
| `SYNC_CONFLICT` | A pull changed `.beads/issues.jsonl`. Read the diff, then call `sync()`. |
| Tools missing after setup | Restart the client. |

When something breaks: `doctor()`, then `sync()`. Use `doctor(repair=true)` only if it reports damage.

## Upgrading from 1.x

2.0.0 is a major release with breaking changes: `br` is the only backend (the `bd` backend and `BEADS_BACKEND` are gone), Python 3.10+ is required, arguments are strict, `reserve` patterns are restricted, writes are owner-only, and runtime data moved to `~/.beads-village/`. Read **Breaking changes** in [CHANGELOG.md](https://github.com/Arayaki/mcp-beads-village/blob/main/CHANGELOG.md) before you upgrade.

## Links

- Repository and issues: [github.com/Arayaki/mcp-beads-village](https://github.com/Arayaki/mcp-beads-village)
- Package: [npmjs.com/package/beads-village](https://www.npmjs.com/package/beads-village)
- [AGENTS.md](https://github.com/Arayaki/mcp-beads-village/blob/main/AGENTS.md), [docs/SETUP.md](https://github.com/Arayaki/mcp-beads-village/blob/main/docs/SETUP.md), [docs/WORKFLOW.md](https://github.com/Arayaki/mcp-beads-village/blob/main/docs/WORKFLOW.md), [CHANGELOG.md](https://github.com/Arayaki/mcp-beads-village/blob/main/CHANGELOG.md)
- [beads_rust](https://github.com/Dicklesworthstone/beads_rust), the `br` tracker
- [Model Context Protocol](https://modelcontextprotocol.io/)

## License

MIT. See [LICENSE](https://github.com/Arayaki/mcp-beads-village/blob/main/LICENSE).
