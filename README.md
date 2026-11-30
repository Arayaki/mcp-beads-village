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

The setup wizard will:
1. Install `br` (beads_rust)
2. Configure your IDE (Claude Code or OpenCode)
3. Install the `beads-village` workflow skill
4. Initialize your workspace

### Manual Setup

<details>
<summary><strong>Install br manually</strong></summary>

```bash
curl -fsSL "https://raw.githubusercontent.com/Dicklesworthstone/beads_rust/main/install.sh" | bash
# or: cargo install --git https://github.com/Dicklesworthstone/beads_rust.git
```

</details>

<details>
<summary><strong>Claude Code</strong></summary>

Project-level (`.mcp.json` in project root):
```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["-y", "beads-village"]
    }
  }
}
```

Or via CLI:
```bash
claude mcp add beads-village -- npx -y beads-village
```
</details>

<details>
<summary><strong>OpenCode</strong></summary>

Edit `~/.config/opencode/config.json`:
```json
{
  "mcp": {
    "beads-village": {
      "type": "local",
      "command": ["npx", "-y", "beads-village"]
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

| Category | Tools | Description |
|----------|-------|-------------|
| **Lifecycle** | `init`, `claim`, `update`, `done`, `reclaim` | Task workflow (atomic claim, plan + acceptance criteria, stale-claim takeover) |
| **Batch** | `batch` | Run up to 20 tools in one call; with `queries`, only matching chunks come back |
| **Context** | `find`, `resume` | Search output kept out of context; 2 KB "where was I" block after compaction/restart |
| **Issues** | `add`, `assign`, `ls`, `show` | Task management (`ls` supports `status="ready"`) |
| **Files** | `reserve`, `release`, `reservations` | Conflict prevention (globs like `src/auth/**`, shared/exclusive locks, region hints) |
| **Messages** | `msg`, `inbox`, `search_messages`, `ack_message` | SQLite-backed messaging with FTS5 search and ack tracking |
| **Status** | `status` | Team visibility (use `include_agents=true` for discovery) |
| **Maintenance** | `sync`, `cleanup`, `doctor` | Housekeeping |
| **Graph Analysis** | `bv_insights`, `bv_plan`, `bv_priority`, `bv_diff` | Requires optional `bv` binary |
| **Dashboard** | `village_tui` | Launch visual TUI dashboard |

---

## Beads Viewer Integration (Optional)

The dashboard works **without `bv`**. Install `bv` only if you need advanced graph analysis.

### Dashboard Features (Built-in, no bv needed)

| Panel | Description |
|-------|-------------|
| **Teams** | Click to filter agents by team |
| **Agents** | Shows online/offline status, current task |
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
│                     Shared via Git                          │
│  .beads/        .mail/           .reservations/             │
│  (tasks)        (messages)       (file locks)               │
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

| Variable | Default | Description |
|----------|---------|-------------|
| `BEADS_AGENT` | `agent-{pid}` | Agent name |
| `BEADS_WS` | Current dir | Workspace path |
| `BEADS_TEAM` | `default` | Team name |

---

## Troubleshooting

| Issue | Solution |
|-------|----------|
| `br: command not found` | `cargo install --git https://github.com/Dicklesworthstone/beads_rust` |
| MCP server not starting | Check Node.js 16+ |
| Tools not appearing | Restart IDE after config |

```bash
# Verify installation
br --version
node --version
npx beads-village --help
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
<summary><strong>Unreleased</strong> - MCP 2026-07-28 & Backend Fixes</summary>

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
  - Run, then replace: any tool result over 4 KB is chunked into a local SQLite FTS5 index (`.mail/context.db`); the agent gets the chunks that best match `intent=` (BM25), a `ref`, and `find(query, ref)` for the rest. `full=true` bypasses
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
- **Role tags on tasks** - `add(tags=["fe"])` to assign tasks to specific roles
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
