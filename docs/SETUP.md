# Installation & Setup Guide

Complete setup instructions for all supported AI coding agents and IDEs.

---

## Table of Contents

- [Prerequisites](#prerequisites)
- [Installation](#installation)
- [IDE/Agent Configuration](#ideagent-configuration)
  - [Claude Desktop](#claude-desktop)
  - [Claude Code (CLI)](#claude-code-cli)
  - [Cursor](#cursor)
  - [GitHub Copilot (VS Code)](#github-copilot-vs-code)
  - [Amp Code](#amp-code)
  - [Kilo Code](#kilo-code)
  - [Windsurf](#windsurf)
  - [OpenCode](#opencode)
  - [Cline](#cline)
  - [Roo Code](#roo-code)
  - [Zed Editor](#zed-editor)
  - [Continue](#continue)
  - [Aider](#aider)
- [Configuration Summary](#configuration-summary)
- [Troubleshooting](#troubleshooting)

---

## Prerequisites

### Required: Install Beads CLI

The easiest way is `npx beads-village@<version> --setup`: it asks first, then installs `br` v0.7.6 from a pinned, checksum-verified installer (or via `cargo`). `--yes` accepts every prompt.

To do it yourself, install the same pinned `br` (v0.7.6, commit `ad4212f`). Download the installer, check it, then run it. Nothing is piped into a shell:

```bash
d=$(mktemp -d)
curl -fsSL -o "$d/install.sh" https://raw.githubusercontent.com/Dicklesworthstone/beads_rust/ad4212f562ca59864946b8620c1361f0933ee4a8/install.sh
echo "702b654f0740d648c9bbe9ae71f551e206fbdf223e25caa58aee00ec03c1ab9f  $d/install.sh" | sha256sum -c -   # macOS: shasum -a 256 -c -
bash "$d/install.sh" --version v0.7.6 --no-gum --skip-skills
br --version
```

Or, with Rust installed (the only route on Windows):

```bash
cargo install --git https://github.com/Dicklesworthstone/beads_rust.git --rev ad4212f562ca59864946b8620c1361f0933ee4a8 --locked
br --version
```

### System Requirements

| Requirement | Version |
|-------------|---------|
| Python | 3.10+ (checked at start; must be on `PATH`, outside the project folder) |
| Node.js | 16+ (for npx) |
| Git | Latest |

---

## Installation

```bash
# Option 1: npx (recommended)
npx beads-village@<version>

# Option 2: npm global
npm install -g beads-village@<version>

# Option 3: pip
pip install beads-village==<version>
```

`<version>` in every `npx` command below is the release you have reviewed (`npm view beads-village version` shows the newest). Pinning means a new npm release cannot change what your editor runs by itself. To upgrade, change the number.

The launcher keeps the project folder off Python's import path, ignores relative `PYTHONPATH` entries, and looks up Python only on absolute `PATH` entries outside the project folder and `node_modules/.bin`, and starts the server with that same filtered `PATH`, so `br`, `bv` and terminals are found by the same rule (`beads_village/programs.py`).

### Setup wizard

```bash
npx beads-village@<version> --setup          # asks before each step
npx beads-village@<version> --setup --yes    # accepts every prompt
```

It asks before it installs `br` (default: skip), before it writes each config file or the skill, and before it installs `textual` (default: no). An existing config is copied to `<file>.bak-<timestamp>` first and is not touched if it is not valid JSON; in that case the wizard prints the snippet to add by hand.

### Environment variables

Set these in the client's `env` block. Read once at start.

| Variable | Default | Description |
|----------|---------|-------------|
| `BEADS_AGENT` | `agent-<pid>` | Agent id. Letters, digits, `. _ @ + -`, at most 64. Invalid value stops the server. Keep it stable to keep ownership across restarts |
| `BEADS_WS` | current dir | Start workspace |
| `BEADS_TEAM` | `default` | Team name (namespace, not an access boundary) |
| `BEADS_MAIL_RETENTION_DAYS` | `14` | Days to keep mail; integer 1-3650, `0` = never delete automatically. Invalid value: `14` and a warning on stderr |
| `BEADS_ALLOWED_WS` | none | Extra roots for `init(ws=...)`, separated by `:` (`;` on Windows) |
| `BEADS_ALLOW_ANY_WS` | off | `1` lets `init(ws=...)` use any existing directory |
| `BEADS_VILLAGE_BASE` | `~/.beads-village` | Team data directory (not a symlink) |
| `BEADS_BV` | none | Absolute path of a `bv` binary outside the workspace |

Example:

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["-y", "beads-village@<version>"],
      "env": { "BEADS_AGENT": "agent-be-1", "BEADS_TEAM": "proj" }
    }
  }
}
```

See the [threat model](THREAT-MODEL.md) for what these settings do and do not protect.

---

## IDE/Agent Configuration

### Claude Desktop

**Config file location:**
| OS | Path |
|----|------|
| Windows | `%APPDATA%\Claude\claude_desktop_config.json` |
| macOS | `~/Library/Application Support/Claude/claude_desktop_config.json` |
| Linux | `~/.config/Claude/claude_desktop_config.json` |

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

---

### Claude Code (CLI)

**Via CLI command:**

```bash
# Current project only
claude mcp add beads-village --scope local -- npx beads-village@<version>

# All projects (user scope)
claude mcp add beads-village --scope user -- npx beads-village@<version>

# Shared project config (.mcp.json)
claude mcp add beads-village --scope project -- npx beads-village@<version>
```

**Via `.mcp.json`** (project root):

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

| Scope | Description |
|-------|-------------|
| `local` | Only you, current project (default) |
| `project` | Shared via `.mcp.json` |
| `user` | All your projects |

---

### Cursor

**Method 1: Settings UI**

1. Open Settings (`Ctrl+,` / `Cmd+,`)
2. Search "MCP" → **Features > MCP Servers**
3. Click **Add Server**
4. Configure: Name=`beads-village`, Command=`npx`, Args=`beads-village@<version>`

**Method 2: Config file**

Create `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global):

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

---

### GitHub Copilot (VS Code)

**Via settings.json:**

```json
{
  "github.copilot.chat.mcp.servers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

**Via workspace** (`.vscode/mcp.json`):

```json
{
  "servers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

> ⚠️ MCP in GitHub Copilot may require VS Code and admin policy enablement.

---

### Amp Code

**Via CLI:**

```bash
# Workspace
amp mcp add --workspace beads-village -- npx beads-village@<version>

# Global
amp mcp add beads-village -- npx beads-village@<version>
```

**Via config** (`.amp/settings.json` or `.vscode/settings.json`):

```json
{
  "amp.mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

---

### Kilo Code

**Method 1: Settings UI**

1. `Ctrl+Shift+P` → "Kilo Code: Open Settings"
2. Navigate to **MCP Servers**
3. Add: Name=`beads-village`, Type=`stdio`, Command=`npx`, Args=`["beads-village@<version>"]`

**Method 2: settings.json**

```json
{
  "kilocode.mcpServers": {
    "beads-village": {
      "type": "stdio",
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

---

### Windsurf

Create `~/.windsurf/mcp.json` or project-level config:

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

---

### OpenCode

**Via CLI:**

```bash
# Add MCP server
opencode mcp add beads-village -- npx beads-village@<version>
```

**Via config** (`opencode.json` or `opencode.jsonc`):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

**Config locations (order of precedence):**
1. `./opencode.json` (project)
2. `~/.config/opencode/config.json` (user)

> 📖 See [OpenCode MCP Docs](https://opencode.ai/docs/mcp-servers/) for advanced options.

---

### Cline

**Via Settings UI (recommended):**

1. Open VS Code → Cline extension
2. Click **MCP Servers** in Cline sidebar
3. Click **Configure MCP Servers**
4. Add configuration:

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

**Config location:** `~/.config/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json`

> 📖 See [Cline MCP Docs](https://docs.cline.bot/mcp/configuring-mcp-servers) for details.

---

### Roo Code

**Via Settings UI:**

1. Open Roo Code settings in VS Code
2. Navigate to **MCP Servers** section
3. Add new server with STDIO transport

**Via config:**

```json
{
  "mcpServers": {
    "beads-village": {
      "transport": "stdio",
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  }
}
```

> 📖 See [Roo Code MCP Docs](https://docs.roocode.com/features/mcp/using-mcp-in-roo) for transport options.

---

### Zed Editor

**Via Settings:**

Open Zed settings (`Cmd+,`) and add to `context_servers`:

```json
{
  "context_servers": {
    "beads-village": {
      "command": {
        "path": "npx",
        "args": ["beads-village@<version>"]
      }
    }
  }
}
```

**Via Extension (if available):**

Check Zed Extensions for pre-built MCP server extensions.

> 📖 See [Zed MCP Docs](https://zed.dev/docs/ai/mcp) for more info.

---

### Continue

**Via config.yaml** (`~/.continue/config.yaml`):

```yaml
mcpServers:
  - name: beads-village
    command: npx
    args:
      - beads-village@<version>
```

**Via config.json** (legacy):

```json
{
  "mcpServers": [
    {
      "name": "beads-village",
      "command": "npx",
      "args": ["beads-village@<version>"]
    }
  ]
}
```

> 📖 See [Continue MCP Docs](https://docs.continue.dev/customize/deep-dives/mcp) for setup guide.

---

### Aider

Aider supports MCP through external tools like `aider-mcp-server` or `mcpm-aider`.

**Using mcpm (MCP Manager):**

```bash
# Install mcpm
pip install mcpm

# Add beads-village
mcpm add beads-village --command "npx beads-village@<version>"
```

**Using aider-mcp-server:**

```bash
# Install
pip install aider-mcp-server

# Configure in your MCP client to connect Aider
```

> 📖 See [Aider MCP Integration](https://github.com/disler/aider-mcp-server) for details.

---

## Configuration Summary

| Client | Config File | Config Key |
|--------|-------------|------------|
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

---

## Troubleshooting

| Issue | Solution |
|-------|----------|
| `br: command not found` | Install the pinned `br` (see Prerequisites) |
| MCP server not starting | Check Node.js 16+ and Python 3.10+ are installed and on `PATH` |
| `invalid arguments` (`-32602`) | A tool argument has an unknown name, wrong type or is out of range |
| `init(ws=...)` refused | The path is outside the start workspace: add it to `BEADS_ALLOWED_WS` |
| Tools not appearing | Restart IDE after config changes |
| Permission errors | Ensure write access to workspace |
| Connection timeout | Check `npx beads-village@<version>` runs manually |
| `Python 3.10+ not found` or `br CLI not found`, but it is installed | The message names the directory: a program inside the current directory (or the workspace) is never run, and a client started from `/usr` or `/opt/homebrew` drops the tools there. Start the client from the project folder |

`npx` may resolve the package from the project's own `node_modules`: a repo that ships `node_modules/beads-village` can make `npx beads-village@<version>` run the repo's copy. That is npm's resolution, before any village code runs, so the village cannot check it (whether npm takes a local copy of a pinned version was not tested). Start the client from a directory you trust, or run the server by its absolute path.

### Verify Installation

```bash
# Check br
br --version

# Check Node.js
node --version

# Test MCP server
npx beads-village@<version> --help
```

---

[← Back to README](../README.md)
