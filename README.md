# Beads Village

[![npm version](https://img.shields.io/npm/v/beads-village.svg)](https://www.npmjs.com/package/beads-village)
[![npm downloads](https://img.shields.io/npm/dm/beads-village.svg)](https://www.npmjs.com/package/beads-village)

Multi-agent MCP server for **task coordination** and **file locking** between AI agents.

Combines [Beads Rust](https://github.com/Dicklesworthstone/beads_rust) (`br`, issue tracking) + built-in Agent Mail (messaging) to enable multiple agents to work on the same codebase without conflicts.

> 💡 **Note:** Messaging is built-in. No external mail server required. Inspired by [MCP Agent Mail](https://github.com/Dicklesworthstone/mcp_agent_mail) concept.

## Use Cases

- **Multi-agent development**: Multiple AI agents working on different parts of a codebase
- **Task queue management**: Agents claim and complete tasks from a shared queue
- **File conflict prevention**: Lock files before editing to prevent merge conflicts
- **Cross-agent communication**: Send messages between agents for coordination

---

## Quick Start

```bash
npx beads-village --setup
```

`npx` runs the newest published release (this file describes 2.0.0; see [CHANGELOG.md](CHANGELOG.md)). To run one you have reviewed: `npx beads-village@<version> --setup`, for example `npx beads-village@2.0.0 --setup`.

The setup wizard will:
1. Offer to install `br` (beads_rust) at a pinned, checksum-verified version (default: skip)
2. Configure your IDE (Claude Code or OpenCode)
3. Install the `beads-village` workflow skill
4. Initialize your workspace
5. Offer to install the dashboard dependency (`textual`, default: no)

It asks before each install and before it writes each config file or the skill. `--yes` (or `-y`) answers every question with its "go ahead" choice. Before it changes an existing config it keeps a backup next to it (`<file>.bak-<timestamp>`), and it stops without writing if the file is not valid JSON. The MCP entry it writes is pinned to the package version (`npx -y beads-village@<version>`), so upgrading means running `--setup` again. Without the `claude` CLI, global Claude scope prints the `claude mcp add` command instead of editing `~/.claude/settings.json`.

### Manual Setup

<details>
<summary><strong>Install br manually</strong></summary>

Pinned to `br` v0.7.6 (commit `ad4212f`). Download the installer to a private temp dir, check it, then run it. Nothing is piped into a shell:

```bash
d=$(mktemp -d)
curl -fsSL -o "$d/install.sh" https://raw.githubusercontent.com/Dicklesworthstone/beads_rust/ad4212f562ca59864946b8620c1361f0933ee4a8/install.sh
echo "702b654f0740d648c9bbe9ae71f551e206fbdf223e25caa58aee00ec03c1ab9f  $d/install.sh" | sha256sum -c -   # macOS: shasum -a 256 -c -
bash "$d/install.sh" --version v0.7.6 --no-gum --skip-skills
```

Or build the same commit with Rust (https://rustup.rs):

```bash
cargo install --git https://github.com/Dicklesworthstone/beads_rust.git --rev ad4212f562ca59864946b8620c1361f0933ee4a8 --locked
```

On Windows use the `cargo` command. To move to a newer `br`, change the version, commit and checksum together (`bin/lib/br-install.js`).

</details>

<details>
<summary><strong>Claude Code</strong></summary>

Project-level (`.mcp.json` in project root):
```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["-y", "beads-village@<version>"]
    }
  }
}
```

Or via CLI:
```bash
claude mcp add beads-village -- npx -y beads-village@<version>
```

Replace `<version>` with the release you have reviewed (`npm view beads-village version` shows the newest). An unpinned `npx beads-village` runs whatever is newest on npm at that moment.
</details>

<details>
<summary><strong>OpenCode</strong></summary>

Edit `~/.config/opencode/config.json`:
```json
{
  "mcp": {
    "beads-village": {
      "type": "local",
      "command": ["npx", "-y", "beads-village@<version>"]
    }
  }
}
```
</details>

<details>
<summary><strong>More IDEs (Claude Desktop, Cursor, Copilot, Cline...)</strong></summary>

See **[Full Setup Guide](docs/SETUP.md)** for all supported IDEs.

</details>

---

## Workflow

```
init() → claim() → reserve() → [work] → done() → RESTART
```

| Step | Description |
|------|-------------|
| `init()` | Join workspace (call FIRST) |
| `claim()` | Get next task |
| `reserve()` | Lock files before editing |
| `done()` | Complete task, release locks |
| RESTART | New session for next task |

📖 **[Detailed Workflow Guide](docs/WORKFLOW.md)** - Patterns, examples, best practices

---

## Documentation Guide

Choose the right documentation for your AI model:

| Document | Best For | Size |
|----------|----------|------|
| **[AGENTS-LITE.md](AGENTS-LITE.md)** | High-capability models (Claude 3.5+, GPT-4+, Gemini Pro) with limited context | ~1.5KB |
| **[AGENTS.md](AGENTS.md)** | All models, comprehensive reference with examples | ~16KB |
| **[docs/SETUP.md](docs/SETUP.md)** | Setup instructions for all IDEs/agents | ~6KB |
| **[docs/WORKFLOW.md](docs/WORKFLOW.md)** | Workflow patterns and best practices | ~5KB |
| **[docs/THREAT-MODEL.md](docs/THREAT-MODEL.md)** | What the server defends against, and what it does not | ~4KB |

### When to Use Which

```
┌─────────────────────────────────────────────────────────────┐
│                    Model Capability                          │
├─────────────────────────────────────────────────────────────┤
│  HIGH (Claude 3.5+, GPT-4o, Gemini 1.5 Pro)                 │
│  └─→ Use AGENTS-LITE.md (minimal tokens, maximum signal)    │
│                                                              │
│  MEDIUM (Claude 3 Haiku, GPT-4o-mini, smaller models)       │
│  └─→ Use AGENTS.md (detailed examples needed)               │
│                                                              │
│  LARGE CONTEXT (128K+ tokens available)                      │
│  └─→ Use AGENTS.md (comprehensive reference)                │
│                                                              │
│  LIMITED CONTEXT (<32K tokens)                               │
│  └─→ Use AGENTS-LITE.md (save tokens for code)              │
└─────────────────────────────────────────────────────────────┘
```

---

## Tools Overview

Tool arguments are strict: unknown arguments, wrong types and out-of-range values are rejected with error `-32602` and nothing runs (see [Argument rules](AGENTS.md#argument-rules)). `done` and `update` work only on issues you own, and your agent id is `BEADS_AGENT` (default `agent-<pid>`, which changes on restart).

| Category | Tools | Description |
|----------|-------|-------------|
| **Lifecycle** | `init`, `claim`, `update`, `done`, `reclaim` | Task workflow (atomic claim, plan + acceptance criteria, stale-claim takeover) |
| **Batch** | `batch` | Run up to 20 tools in one call (at most 10 writes; not `cleanup`, `doctor`, `reclaim`); with `queries`, only matching chunks come back |
| **Context** | `find`, `resume` | Search output kept out of context; 2 KB "where was I" block after compaction/restart |
| **Issues** | `add`, `assign`, `ls`, `show` | Task management (`ls` supports `status="ready"`) |
| **Files** | `reserve`, `release`, `reservations` | Conflict prevention (globs like `src/auth/**`, shared/exclusive locks, region hints). Advisory, max 50 paths per call, `ttl` 1-3600 s |
| **Messages** | `msg`, `inbox`, `search_messages`, `ack_message` | SQLite-backed messaging with FTS5 search and ack tracking. Read and ack state is per agent |
| **Status** | `status` | Team visibility (use `include_agents=true` for discovery) |
| **Maintenance** | `sync`, `cleanup`, `doctor` | Housekeeping. `doctor` only checks; `repair=true` rebuilds the DB. `cleanup` prunes stored output and expired locks; `issues=true` also deletes old closed issues |
| **Graph Analysis** | `bv_insights`, `bv_plan`, `bv_priority`, `bv_diff` | Requires optional `bv` binary |
| **Dashboard** | `village_tui` | Launch visual TUI dashboard |

---

## Beads Viewer Integration (Optional)

The dashboard works **without `bv`**. Install `bv` only if you need advanced graph analysis.

### Dashboard Features (Built-in, no bv needed)

| Panel | Description |
|-------|-------------|
| **Teams** | Click to filter agents by team |
| **Agents** | Shows online/offline status, current task. Read from the agent registry only; entries from a repo's `agents.json` are shown as offline "(unverified)" |
| **Tasks Board** | Kanban view (Open/In Progress/Blocked/Closed) |
| **Task Detail** | Click any task for full details + activity |
| **File Locks** | Active file reservations with TTL |
| **Messages** | Recent broadcasts and done notifications |
| **Filter Recipes** | Quick filters: All, Actionable, Blocked, High Impact, Stale |

### Graph Insights (Requires `bv`)

| Feature | Without bv | With bv |
|---------|------------|---------|
| Keystones, Bottlenecks | ❌ | ✅ |
| PageRank, Betweenness | ❌ | ✅ |
| Cycle Detection | ❌ | ✅ |
| Parallel Execution Plan | ❌ | ✅ |

### Launch Dashboard

The dashboard needs `textual`. Install it with `python3 -m pip install 'textual>=0.40.0,<9'` (or let `npx beads-village --setup` do it). On systems where pip refuses to touch the system Python (PEP 668), use `pipx` or a virtual environment.

```bash
# Run dashboard for current directory
python -m beads_village.dashboard

# Run dashboard for specific workspace
python -m beads_village.dashboard /path/to/workspace
```

### Keyboard Shortcuts

| Key | Action |
|-----|--------|
| `1-8` | Focus different panels |
| `Tab` | Navigate between panels |
| `j/k` | Scroll up/down |
| `r` | Refresh data |
| `t` | Toggle dark/light theme |
| `q` | Quit |

### Alternative: bv Binary (Go)

For advanced graph analysis, install the optional `bv` binary:

### Installation

```bash
# Option 1: Go install (recommended)
go install github.com/Dicklesworthstone/beads_viewer/cmd/bv@latest

# Option 2: Download binary from releases
# https://github.com/Dicklesworthstone/beads_viewer/releases
```

Beads Village finds `bv` on `PATH` (trusted directories only: no relative entry, no `node_modules/.bin`, nothing inside the project folder) or at `BEADS_BV=/abs/path/to/bv`. It never downloads `bv` and never runs one from inside the workspace.

### New Tools (when bv available)

| Tool | Description |
|------|-------------|
| `bv_insights` | Graph analysis (PageRank, Betweenness, bottlenecks, cycles) |
| `bv_plan` | Parallel execution tracks for multi-agent work |
| `bv_priority` | Priority recommendations based on graph metrics |
| `bv_diff` | Compare changes between git revisions |

> **Note:** `bv_tui` and `bv_status` have been merged into `village_tui` and `status(include_bv=true)`

### Usage Examples

```python
# Get graph insights for AI decision making
bv_insights()

# Get priority recommendations
bv_priority(limit=5)

# Launch unified TUI dashboard
village_tui()

# Check bv availability via status
status(include_bv=True)
```

### Architecture with bv

```
┌─────────────────────────────────────────────────────────────┐
│                     MCP Beads Village                        │
├─────────────────────────────────────────────────────────────┤
│  Core Tools              │  bv Tools (optional)             │
│  ──────────              │  ─────────────────               │
│  init, claim, done       │  bv_insights (graph metrics)     │
│  reserve, release        │  bv_plan (execution tracks)      │
│  msg, inbox              │  bv_priority (recommendations)   │
│  ls, show, add           │  bv_tui (dashboard)              │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌─────────────────────────────────────────────────────────────┐
│                     bv Binary (Go)                           │
│  - 9 Graph algorithms: PageRank, Betweenness, HITS, etc.    │
│  - Robot mode: Pre-computed JSON for AI agents              │
│  - TUI mode: Kanban, graph viz, insights dashboard          │
└─────────────────────────────────────────────────────────────┘
```

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│  In the workspace:   .beads/ (tasks, shared via Git)        │
│                      .reservations/ (file locks, local)     │
│  In ~/.beads-village/: mail.db + context.db per workspace,  │
│                      team mail, agent registry (0700/0600)  │
└─────────────────────────────────────────────────────────────┘
        ▲               ▲                  ▲
        │               │                  │
   ┌────┴────┐    ┌─────┴────┐      ┌──────┴─────┐
   │ Agent 1 │    │ Agent 2  │      │  Agent 3   │
   │ (FE)    │    │ (BE)     │      │  (Mobile)  │
   └─────────┘    └──────────┘      └────────────┘
        │               │                  │
        └───────────┬────┘─────────────────┘
                    ▼
          ┌──────────────────────┐
          │  br (beads_rust) CLI │
          └──────────────────────┘
```

Files that come from a repository (`.mail/*.json`, `.reservations/*.json`, `.beads-village/agents.json`) are untrusted input: they are validated, size-capped and never decide who owns an issue.

---

## Configuration Summary

| Client | Config Location | Config Key |
|--------|-----------------|------------|
| Claude Desktop | `claude_desktop_config.json` | `mcpServers` |
| Claude Code | `.mcp.json` | `mcpServers` |
| Cursor | `.cursor/mcp.json` | `mcpServers` |
| GitHub Copilot | `settings.json` | `github.copilot.chat.mcp.servers` |
| Amp Code | `.amp/settings.json` | `amp.mcpServers` |
| Kilo Code | `settings.json` | `kilocode.mcpServers` |
| Windsurf | `~/.windsurf/mcp.json` | `mcpServers` |
| OpenCode | `opencode.json` | `mcpServers` |
| Cline | Cline settings | `mcpServers` |
| Roo Code | Roo settings | `mcpServers` |
| Zed | Zed settings | `context_servers` |
| Continue | `config.yaml` | `mcpServers` |

📖 **[Complete Setup Instructions](docs/SETUP.md)**

---

## Environment Variables

Read once when the server starts.

| Variable | Default | Description |
|----------|---------|-------------|
| `BEADS_AGENT` | `agent-{pid}` | Agent id and the owner name `br` records. Letters, digits, `. _ @ + -`, at most 64, no `..`. An invalid value stops the server at start. Set it to keep ownership of your claims across restarts |
| `BEADS_WS` | Current dir | Workspace the server starts in |
| `BEADS_TEAM` | `default` | Team name (a namespace, not an access boundary). An invalid value falls back to `default` with a warning |
| `BEADS_ALLOWED_WS` | none | Extra roots that `init(ws=...)` may move into, separated by `:` (`;` on Windows). Without it, `init(ws=...)` must stay inside the start workspace |
| `BEADS_ALLOW_ANY_WS` | off | Set to `1` to let `init(ws=...)` use any existing directory (old behaviour) |
| `BEADS_VILLAGE_BASE` | `~/.beads-village` | Team data directory. Must not be a symlink |
| `BEADS_BV` | none | Absolute path of a `bv` binary outside the workspace |
| `BEADS_DIR` | none | `br`'s own variable, passed through. Every `br` call gets `--db=<BEADS_DIR or workspace>/.beads/beads.db`; `br` is refused (`UNSAFE_WORKSPACE`) if `.beads` or `beads.db` is a symlink, `.beads/redirect` is anything but a one-hop link to the `.beads` of another worktree of the same git repo (then `--db` names that target), or `.beads/metadata.json` points outside `.beads`; the error says to set `BEADS_DIR`. Also refused: a `.beads/config.yaml` that sets anything but `issue_prefix`, the id length keys, `default_priority`, `default_type`, `display.color`, `sync.history_enabled`, `inherited_context.enabled` (the village sets database, actor, import/flush, locks and claim rules itself; `br_settings.py` lists every setting), a `.beads/routes.jsonl` with a route, and `metadata.json` with `deletions_retention_days` or a `backend` other than sqlite. The environment `br` sees is built: every `BD_*`, `BR_*`, `BEADS_*` (except `BEADS_DIR`) and `FSQLITE_*` variable is dropped and the safe values are set |

## Security

Beads Village runs as one MCP server per agent. All agents of one OS user share the workspace, `~/.beads-village/` and the `br` database. It defends against a confused or prompt-injected agent, hostile files in a cloned repo, and hostile message text. It does **not** defend against another process of the same OS user: locks are advisory, and teams, `leader` and `BEADS_AGENT` are labels, not access controls.

What this means in practice:

- Every tool call is checked against a strict schema. Ids, team and agent names are validated before they become a path, a file name or a `br` argument, and `br` always gets `--` before user values.
- `init(ws=...)` cannot leave the start workspace unless you allow it (`BEADS_ALLOWED_WS`, `BEADS_ALLOW_ANY_WS=1`).
- `done` and `update` act only on your own issues (or unassigned ones); take over abandoned work with `reclaim`.
- Mail databases and the agent registry live in `~/.beads-village/`, not in the repo. Mail databases, the stored-output index (`context.db`, per workspace in `~/.beads-village/.workspaces/<hash>/`) and the agent registry live there; only file locks (`.reservations/`) stay in the workspace. All of it is private (directories 0700, files 0600), and a symlink in one of these places is refused.
- Nothing from the repo is executed: no `bv` from the workspace, `br`, `bv`, Python and terminals are only taken from `PATH` directories outside the project folder and every `node_modules/.bin` (one rule, `beads_village/programs.py` and `bin/lib/exec.js`), and the launcher keeps the current directory off Python's import path.
- Install steps are pinned and verified (see Quick Start). The setup wizard asks before it installs or writes anything.
- Teams are separate namespaces, not an access boundary. Do not put secrets in messages.

Full model, attackers, decisions and known limits: **[docs/THREAT-MODEL.md](docs/THREAT-MODEL.md)**.

---

## Troubleshooting

| Issue | Solution |
|-------|----------|
| `br: command not found` | `npx beads-village --setup`, or the pinned install in Manual Setup |
| MCP server not starting | Check Node.js 16+ and Python 3.10+ on `PATH`. A Python inside the project folder or `node_modules/.bin` is ignored; put Python on `PATH` elsewhere |
| `invalid arguments` (`-32602`) | A tool argument has an unknown name, wrong type or is out of range. Fix it and call again |
| `done`/`update` refused: claimed by another agent | Your agent id changed. Set the same `BEADS_AGENT` as the session that claimed it, or call `reclaim()` |
| `init(ws=...)` refused | The path is outside the start workspace. Add it to `BEADS_ALLOWED_WS` |
| Tools not appearing | Restart IDE after config |

```bash
# Verify installation
br --version
node --version
npx beads-village@<version> --help
```

---

## Links

- [Beads Rust](https://github.com/Dicklesworthstone/beads_rust) - `br`, the issue tracker this server uses
- [Beads](https://github.com/steveyegge/beads) - The original idea by Steve Yegge
- [Beads Best Practices](https://steve-yegge.medium.com/beads-best-practices-2db636b9760c)
- [MCP Agent Mail](https://github.com/Dicklesworthstone/mcp_agent_mail) - Inspiration for messaging concept
- [Model Context Protocol](https://modelcontextprotocol.io/)

---

## Changelog

<details>
<summary><strong>v2.0.0</strong> - br only, strict arguments, security hardening, MCP 2026-07-28 (full notes: <a href="CHANGELOG.md">CHANGELOG.md</a>)</summary>

**Security hardening** (see [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md)):
- Strict tool schemas: unknown arguments, wrong types and out-of-range values fail with `-32602`; ids, team, agent and role names are pattern-checked; `intent` and `full` are declared on every tool except `find`/`resume`
- `br`/`bv` calls go through one argv builder (`--` before user values, `--actor` always the server's agent id)
- `init(ws=)` stays inside the start workspace or `BEADS_ALLOWED_WS` (`BEADS_ALLOW_ANY_WS=1` restores the old behaviour); `init` changes nothing when it fails; an invalid `BEADS_AGENT` stops the server at start
- The owner rule (`br` assignee = `BEADS_AGENT`, unassigned is open) is checked in the one place that writes `br` (`BeadsBackend.run`), so `done`, `update`, `defer`, `undefer`, `assign` and any new tool obey it (`NOT_OWNER`); `update` and `done` use `--if-unchanged`; `done` releases only your own locks
- Every `br` call is pinned with `--db` to the workspace (or `BEADS_DIR`); a repo cannot redirect it with `config.yaml` (any key but a few harmless ones; `db:`, `no-db`, `sync.*`, `actor` and the rest make the workspace unsafe), `routes.jsonl` or a symlinked `.beads`, and `br` never sees an inherited `BD_*`/`BR_*`/`BEADS_*` setting (`br_settings.py`), and a `.beads/redirect` is followed only to a worktree of the same git repo (git worktrees keep working; any other redirect is refused with a hint to set `BEADS_DIR`). `sync` refuses an import that would change the owner or status of a claimed issue; the refusal carries a `digest` of the JSONL bytes it judged, and `sync(accept=[ids], digest=<that digest>)` imports exactly those ids and exactly those bytes after a person reviewed them (if a claimed issue would change and the file changed since, it is refused again with its new digest), and it is the only import: every `br` write is sent with `--no-auto-import` and names the ids
- Locks: linear-time glob matching, symlinks resolved, `ttl` 1-3600, max 50 paths per call and 100 locks per agent, forged lock files bounded; a lock pattern must start at a literal directory (`src/**/*.py`; `**/*.py`, `*/x` and `**` are refused), a lone top-level name or glob (`*.md`) is fine; a full lock directory drops expired files first, and in a flood also unusable files and locks older than 10 minutes of agents the registry has not seen for an hour, and names the biggest holders; one cross-platform lock primitive
- Messaging: read/ack state per agent, `search_messages` only returns messages you may read, `ack_message(global=)` removes cross-mailbox ambiguity, replies only for `ack_required`; workspace `mail.db` and the stored-output index `context.db` moved to `~/.beads-village/.workspaces/<hash>/` (old local mail in `<workspace>/.mail/*.db` is not migrated); agent registry moved to `~/.beads-village/<team>/agents/registry/`
- Dashboard: no markup injection, agents come from the registry only, `br show` gets a validated id
- `doctor()` is check-only (`repair=true` repairs); `cleanup(days)` prunes stored output and expired locks, closed issues only with `issues=true`; `defer(until=)` works
- `batch` refuses `cleanup`, `doctor`, `reclaim`, and more than 10 writes
- JSON-RPC: parse errors answer `-32700`, lines over 8 MiB `-32600`, a crash in a handler `-32603`; the server survives every bad request
- Stored output: size caps (1 MiB per output, 16 MiB total, 40 MiB db file, 4 MiB WAL), only your own output is searchable, the store file is private and schema-checked
- Install: `br` pinned and checksum-verified, no `curl | bash`; setup asks before installing or writing; configs are backed up and written atomically; written MCP entries pin `beads-village@<version>`; the launcher keeps the current directory off Python's import path; `textual` is bounded to `<9`
- `bv` is never downloaded and never run from the workspace (`BEADS_BV` or `PATH`)
- Runtime files (`.beads-village/agents.json`, `.beads/.br_history/`) are no longer tracked

**Protocol:**
- Dual-era MCP server: supports `2026-07-28` (per-request `_meta`, `server/discover`) and legacy `2025-11-25` / `2025-06-18` / `2025-03-26` / `2024-11-05` via `initialize`
- `initialize` now echoes the client's version instead of always answering `2024-11-05`
- Unknown tool now returns `-32602` (Invalid params), per spec
- Notifications never get a response
- `serverInfo.version` and the tool count in `instructions` now come from the code (were hardcoded `2.0` / `21`)

**Features:**
- `claim()` is atomic (`br update --claim`): two agents can never own the same task; a lost race moves to the next candidate
- `claim()` ranks work with `br scheduler` (priority + dependency impact) instead of taking the first ready task
- Every write records the agent as `--actor` in br's audit trail
- New `reclaim()` tool: lists stale claims and takes over abandoned ones via `br coordination`, using live reservations and agent heartbeats as evidence
- `reserve()` accepts directories and globs (`*`, `**`, `?`); overlapping patterns conflict. Check + write runs under a cross-process lock
- Tool results carry `structuredContent`; core tools declare `outputSchema`; tool errors set `isError`
- Agent heartbeat is refreshed on every tool call

- Context saving, adapted from [context-mode](https://github.com/mksglu/context-mode):
  - Run, then replace: any tool result over 4 KB is chunked into a local SQLite FTS5 index (`context.db`, in `~/.beads-village/.workspaces/<hash>/`, outside the repo); the agent gets the chunks that best match `intent=` (BM25), a `ref`, and `find(query, ref)` for the rest. `full=true` bypasses
  - `batch(ops, queries)`: gather and ask in one round trip; only the chunks that answer the queries return. Without queries, results are clipped head 60% + tail 40%
  - `resume()`: deterministic 2 KB state block (task, acceptance left, last note, locks, unread, recent errors), whole items or pointers, never cut text. Finds open claims by assignee after a restart
  - Every call is journaled; `status(include_stats=true)` shows raw vs sent bytes per tool
- New `batch(ops=[...])` tool runs several tools in one call (shared session state)
- Acceptance criteria: `add(ac=[...])`, `update(plan, note, check, ac)`; `done()` refuses while items are unticked (`force=true` overrides)
- Workflow guides as MCP resources: `beads://workflow/overview`, `/task-creation`, `/coordination`
- `inbox()` hides own, duplicate, and low-importance notices by default (`all=true` shows them)
- `doctor()` returns a short summary (`verbose=true` for br's full report); `sync()` returns counts only
- `bv_*` tools are hidden from `tools/list` when `bv` is not installed; default-valued annotations are omitted
- `ls()` pages in br (`--limit/--offset`) instead of loading every issue

**Performance:**
- `claim()` makes 2 br calls instead of 4, `done()` 2 instead of 3 (one is the acceptance check; br auto-flushes, so `sync` was redundant)
- `doctor()` output: ~20 KB → ~0.3 KB

**Breaking:**
- Dropped the `bd` (Go) backend and `BEADS_BACKEND`. Only `br` (beads_rust) is supported
- Dashboard now reads tasks with `br`

**Fixes:**
- `init` on `br` no longer falls through to a parent `.beads/` (e.g. `~/.beads`); the DB is pinned to the workspace
- `init` no longer hides real errors that happen to contain the word "already"
- `claim()` role filtering now works: br returns role tags as `labels`, not `tags`

**Requirements:** Python 3.10+ (3.8 and 3.9 are end-of-life)

</details>

<details>
<summary><strong>v1.5.0</strong> - Setup Wizard & Workflow Skill</summary>

**Setup Wizard:**
- `npx beads-village --setup` — interactive one-command setup
- Installs backend (`br` or `bd`), configures IDE, initializes workspace
- Supports Claude Code (project/global) and OpenCode
- Bundled `beads-village` workflow skill auto-installed

**Cleanup:**
- Removed hive-agent bridge code, tests, and documentation
- Fixed `package.json` files glob to include Python subpackages

</details>

<details>
<summary><strong>v1.4.0</strong> - Dual Backend Support & Major Refactor</summary>

**Dual Backend Support:**
- Added Beads Rust (`br`) as alternative backend alongside Beads Go (`bd`)
- Auto-detection of available backend at runtime (`BEADS_BACKEND` env var to override)
- Backend-aware command translation for `sync` and `cleanup` operations

**Architecture Refactor:**
- Removed legacy daemon client (`bd_daemon_client.py`) - daemon was removed in Beads Go v0.51+
- Extracted tool functions into `beads_village/tools/` package (6 modules)
- Extracted helpers and state into separate modules (`helpers.py`, `state.py`)
- Server.py reduced from ~1200 lines to ~150 lines

**Bug Fixes:**
- Fixed TOCTOU race condition in file reservations (atomic `O_CREAT|O_EXCL`)
- Fixed `sync` command (now uses `dolt push/pull` for bd, `br sync` for br)
- Fixed `cleanup` command (now uses `admin cleanup` subcommand)
- Fixed `bv` version detection to support v2+ and future versions
- Fixed version mismatch between `pyproject.toml` and `package.json`

**Messaging Enhancements:**
- Added `cc` (carbon copy) support to `msg` tool
- Added `thread` parameter for threaded conversations
- Added `ack_required` flag for read acknowledgements
- Added `thread` filter to `inbox` tool
- Message cleanup utility for old messages

**Testing:**
- Added comprehensive test suite (64 tests covering server, tools, and modules)

</details>

<details>
<summary><strong>v1.3.2</strong> - Dashboard Launch Fix (Windows)</summary>

**Bug Fixes:**
- Fixed `village_tui` tool not launching dashboard correctly on Windows
- Improved command escaping for paths with spaces

</details>

<details>
<summary><strong>v1.3.1</strong> - CLI Flag Fix</summary>

**Bug Fixes:**
- Fixed `--tag` flag error in `add` tool - now uses correct `--labels` flag for `bd create`
- Fixed `--tag` flag error in `assign` tool - now uses correct `--add-label` flag for `bd update`
- Fixed CLI fallback detection for `--labels` and `--add-label` flags

</details>

<details>
<summary><strong>v1.3.0</strong> - Tool Consolidation & Dashboard Enhancements</summary>

**Tool Consolidation (26 → 21 tools):**
- `broadcast` merged into `msg(global=true, to="all")`
- `discover` merged into `status(include_agents=true)`
- `ready` merged into `ls(status="ready")`
- `bv_status` merged into `status(include_bv=true)`
- `bv_tui` merged into `village_tui`

**Dashboard Enhancements:**
- Added **Graph Insights** panel (Keystones, Influencers, Cycles)
- Added **Filter Recipes** panel (All, Actionable, Blocked, High Impact, Stale)
- Dashboard works without `bv` binary (graph insights require bv)
- Improved scrollbar and alignment
- Status icons for issues (○ open, ◐ in_progress, ✕ blocked, ✓ closed)
</details>

<details>
<summary><strong>v1.2.0</strong> - Textual Dashboard & Optimizations</summary>

- **Built-in Textual Dashboard** - `python -m beads_village.dashboard` for monitoring
- **Stateless team discovery** - Dashboard reads agents from `.mail` messages (no registry file needed)
- **Cross-workspace task lookup** - Task details fetched from correct workspace
- **I/O optimization** - Mail messages cached, reducing disk reads by 80%
- **UX improvements** - Click navigation: Teams → Agents → Tasks → Task Detail
</details>

<details>
<summary><strong>v1.1.2</strong> - Role-Based Task Assignment</summary>

- **Leader/Worker agents** - `init(leader=true)` for leaders, `init(role="fe")` for workers
- **Role tags on tasks** - `add(title="...", tags=["fe"])` to assign tasks to specific roles
- **Auto-filtered claim** - Workers only see tasks matching their role
- **assign() tool** - Leaders can explicitly assign tasks to roles
</details>

<details>
<summary><strong>v1.1.1</strong> - Token Optimization</summary>

- **Tool descriptions reduced by ~50%**
- **Instructions reduced by ~80%**
- **Added AGENTS-LITE.md** - 1.3KB quick reference
</details>

---

## License

MIT
