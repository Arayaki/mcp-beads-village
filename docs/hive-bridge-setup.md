# Hive Bridge Setup Guide

Integrate Beads Village with Agent Hive for reliable multi-agent file locking and coordination.

---

## Table of Contents

- [Overview](#overview)
- [Prerequisites](#prerequisites)
- [Setup Steps](#setup-steps)
- [Verification](#verification)
- [Bridge Tools Reference](#bridge-tools-reference)
- [Troubleshooting](#troubleshooting)

---

## Overview

The Beads-Hive bridge connects Agent Hive's task orchestration with Beads Village's file locking and messaging. This provides:

- **Reliable file locking on Windows** (JSON-based TTL instead of OS file handles)
- **Cross-agent coordination** via Beads Village messaging
- **Automatic lock cleanup** (no stale `.lock` files)
- **Optional integration** that does not modify Agent Hive source

The bridge activates automatically when a `.hive/` directory exists in the workspace.

---

## Prerequisites

| Requirement | How to Check |
|-------------|--------------|
| Beads Village MCP server | `npx beads-village --help` |
| Agent Hive (OpenCode) | `opencode --version` |
| Beads CLI (`bd` or `br`) | `bd --version` or `br --version` |
| Node.js 16+ | `node --version` |
| Python 3.8+ | `python --version` |

---

## Setup Steps

### 1. Ensure Beads Village MCP server is in `.mcp.json`

Your project root must have a `.mcp.json` that includes the Beads Village server:

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["beads-village"]
    }
  }
}
```

If you run the server from source:

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "python",
      "args": ["-m", "beads_village.server"],
      "cwd": "/path/to/mcp-beads-village"
    }
  }
}
```

### 2. Copy the skill file to the OpenCode skills directory

Copy the `beads-bridge` skill so Agent Hive agents can load it:

```bash
# Create the skill directory
mkdir -p ~/.config/opencode/skills/beads-bridge/

# Copy the skill file (adjust source path)
cp skills/beads-bridge/SKILL.md ~/.config/opencode/skills/beads-bridge/SKILL.md
```

On Windows (PowerShell):

```powershell
# Create directory
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.config\opencode\skills\beads-bridge"

# Copy skill file
Copy-Item skills\beads-bridge\SKILL.md "$env:USERPROFILE\.config\opencode\skills\beads-bridge\SKILL.md"
```

Verify the file is in place:

```bash
cat ~/.config/opencode/skills/beads-bridge/SKILL.md | head -5
```

You should see the YAML frontmatter with `name: beads-bridge`.

### 3. Add skill configuration to `agent_hive.json`

Edit (or create) `~/.config/opencode/agent_hive.json` and add the `beads-bridge` skill to the agents that need it:

```json
{
  "agents": {
    "forager-worker": {
      "autoLoadSkills": ["beads-bridge"]
    },
    "hive-master": {
      "skills": ["beads-bridge"]
    }
  }
}
```

| Field | Agent | Effect |
|-------|-------|--------|
| `autoLoadSkills` | `forager-worker` | Skill is loaded automatically when the worker starts |
| `skills` | `hive-master` | Skill is available for the master to load on demand |

If you already have an `agent_hive.json` with other settings, merge the `beads-bridge` entries into your existing `agents` block. Do not replace the entire file.

### 4. Verify the skill loads correctly

Start an OpenCode session and test that the skill is accessible:

```
hive_skill("beads-bridge")
```

This should return the skill content. If it does, the bridge is configured.

---

## Verification

Run these checks to confirm the setup is complete:

| Check | Command | Expected |
|-------|---------|----------|
| MCP server runs | `npx beads-village --help` | Shows help text |
| Skill file exists | Check `~/.config/opencode/skills/beads-bridge/SKILL.md` | File present with YAML frontmatter |
| Config is valid | Parse `~/.config/opencode/agent_hive.json` | Valid JSON, no syntax errors |
| Skill loads | `hive_skill("beads-bridge")` in OpenCode | Returns skill content |
| Bridge tools appear | `hive_status_bridge()` in workspace with `.hive/` | Shows `{"hive": {"active": true, ...}}` |

---

## Bridge Tools Reference

When `.hive/` exists in the workspace, three additional tools become available:

| Tool | Description |
|------|-------------|
| `hive_lock(paths, task, ttl)` | Reserve files for a Hive task using Beads Village locking |
| `hive_unlock()` | Release all Hive-related file reservations |
| `hive_status_bridge()` | Combined Hive + Beads Village status |

These tools wrap Beads Village's `reserve`/`release` with Hive-aware defaults (900s TTL, `hive:<task>` reason prefix).

---

## Troubleshooting

### Windows File Lock Issues

Agent Hive's native locking uses `O_CREAT | O_EXCL | O_WRONLY` file handles. On Windows (NTFS), this can leave stale `.lock` files when:

- A process crashes without cleanup
- File handles are held beyond the TTL
- The parent directory does not exist yet (causes ENOENT)

**Symptoms:**

- `ENOENT` errors during lock acquisition
- `.lock` files that persist after agent exits
- "File locked by another process" when no agent is active

**Solutions:**

1. **Use the bridge tools instead of native locks.** The bridge uses JSON-based TTL timestamps, not file handles. Stale reservations are cleaned up automatically on every `reservations()` and `reserve()` call.

2. **Manually remove stale lock files.** If you see `.lock` files in `.hive/`:

   ```powershell
   # Find stale lock files (PowerShell)
   Get-ChildItem -Path .hive -Recurse -Filter "*.lock" | Remove-Item -Force
   ```

   ```bash
   # Find stale lock files (bash)
   find .hive -name "*.lock" -delete
   ```

3. **Check reservation state.** Use the Beads Village tools to inspect active locks:

   ```
   reservations()
   ```

   Expired reservations are cleaned up automatically.

### Skill Not Loading

| Symptom | Cause | Fix |
|---------|-------|-----|
| `hive_skill("beads-bridge")` returns nothing | Skill file missing or wrong path | Verify `~/.config/opencode/skills/beads-bridge/SKILL.md` exists |
| Skill loads but agents do not use it | Not in `agent_hive.json` | Add `autoLoadSkills` or `skills` entry (see step 3) |
| JSON parse error on startup | Invalid `agent_hive.json` | Validate with `python -m json.tool ~/.config/opencode/agent_hive.json` |

### Bridge Tools Not Appearing

| Symptom | Cause | Fix |
|---------|-------|-----|
| `hive_lock` tool not found | No `.hive/` directory | Initialize Hive in your workspace first |
| Only 21 tools instead of 24 | Bridge not registered | Confirm `.hive/` exists and restart the MCP server |
| `hive_status_bridge` shows `"active": false` | `.hive/` missing or not a directory | Create `.hive/` or check path |

### General Issues

| Issue | Solution |
|-------|----------|
| MCP server not starting | Check `npx beads-village` runs manually; verify Node.js 16+ |
| Config changes not taking effect | Restart the OpenCode session after editing `agent_hive.json` |
| Permission errors on Windows | Run terminal as Administrator, or check folder permissions |
| `bd`/`br` not found | Install Beads CLI: `pip install beads` or `cargo install --git https://github.com/Dicklesworthstone/beads_rust` |

---

[<- Back to README](../README.md) | [Setup Guide](SETUP.md) | [Workflow Guide](WORKFLOW.md)
