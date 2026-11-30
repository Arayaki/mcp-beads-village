> **Historical design (2026-03-30).** The wizard no longer pipes `install.sh` into a shell, supports only `br`, asks before installing or writing anything, backs up configs it changes and writes `beads-village@<version>` into them. Current behaviour: see the README Quick Start and `docs/SETUP.md`.

# Setup Wizard Design — `npx beads-village --setup`

## Summary

A single-command interactive setup wizard that installs a beads backend (`br` or `bd`), configures the MCP server for Claude Code or OpenCode, installs the workflow skill, and initializes the workspace. Cross-platform via Node.js.

## Entry Point

```bash
npx beads-village --setup
```

Detected in `bin/beads-village.js` — if `process.argv` includes `--setup`, run the wizard instead of spawning the Python MCP server.

## Flow

```
1. Print banner "Beads Village Setup"
2. Check prerequisites: node (already running), git
3. Prompt: backend → br (default) / bd
4. Install backend if not found on PATH
   - br: run curl install script (Linux/macOS) or cargo install (fallback)
   - bd: npm install -g @beads/bd
5. Prompt: IDE → claude-code (default) / opencode
6. Prompt: workspace path → default cwd
7. Prompt: agent name → default based on IDE choice
8. Write IDE config:
   - Claude Code: .mcp.json in workspace root
   - OpenCode: ~/.config/opencode/config.json (merge into existing)
9. Install workflow skill:
   - Claude Code: ~/.claude/skills/beads-village-workflow/SKILL.md
   - OpenCode: ~/.config/opencode/skills/beads-village-workflow/SKILL.md
10. Run `br init` or `bd init` in workspace (if .beads/ doesn't exist)
11. Print summary and next steps
```

## Backend Installation

### br (Rust) — default
- **Detect**: `which br` / `where br`
- **Linux/macOS** (as shipped now): download `install.sh` from a pinned commit, verify its sha256, run it with `--version v0.7.6 --no-gum --skip-skills` (never `curl ... | bash`)
- **Windows**: `cargo install --git https://github.com/Dicklesworthstone/beads_rust.git --rev <pinned commit> --locked`
- **Fallback**: If curl install fails, try `cargo install`

### bd (Go)
- **Detect**: `which bd` / `where bd`
- **All platforms**: `npm install -g @beads/bd`
- **Fallback**: `go install github.com/steveyegge/beads/cmd/bd@latest`

## IDE Configuration

### Claude Code — `.mcp.json`

Written to `{workspace}/.mcp.json`:

```json
{
  "mcpServers": {
    "beads-village": {
      "command": "npx",
      "args": ["-y", "beads-village"],
      "env": {
        "BEADS_AGENT": "{agent_name}",
        "BEADS_WS": "{workspace}"
      }
    }
  }
}
```

If `.mcp.json` already exists, merge the `beads-village` key into existing `mcpServers`.

### OpenCode — `~/.config/opencode/config.json`

Merge into existing config:

```json
{
  "mcp": {
    "beads-village": {
      "type": "local",
      "command": ["npx", "-y", "beads-village"],
      "env": {
        "BEADS_AGENT": "{agent_name}",
        "BEADS_WS": "{workspace}"
      }
    }
  }
}
```

## Skill Installation

The skill `beads-village-workflow` is shipped inside the package at `skills/beads-village-workflow/SKILL.md`. The setup wizard copies it to the IDE's skill directory:

| IDE | Target path |
|-----|-------------|
| Claude Code | `~/.claude/skills/beads-village-workflow/SKILL.md` |
| OpenCode | `~/.config/opencode/skills/beads-village-workflow/SKILL.md` |

## Implementation Details

- All prompts use Node.js `readline` (no external deps like inquirer)
- Colors via ANSI escape codes (no chalk dependency)
- Child process spawning via `child_process.execSync` / `spawn`
- Cross-platform path handling via `path` module
- JSON file read/write via `fs` module with merge logic
- Skill file copied via `fs.cpSync` (recursive)
- Error handling: if backend install fails, print manual instructions and continue with config

## Files Changed

- `bin/beads-village.js` — add `--setup` flag detection, import setup module
- `bin/setup.js` (new) — the setup wizard logic
- `skills/beads-village-workflow/SKILL.md` (new) — bundled workflow skill
- `package.json` — add `skills/` to `files` array for npm publish

## Non-Goals

- No GUI / TUI (simple readline prompts)
- No auto-update mechanism
- No team/multi-agent setup (just single agent init)
- No Cursor/Claude Desktop support (only Claude Code + OpenCode)
