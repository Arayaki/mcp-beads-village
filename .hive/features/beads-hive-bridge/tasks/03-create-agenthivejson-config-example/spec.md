# Task: 03-create-agenthivejson-config-example

## Feature: beads-hive-bridge

## Dependencies

- **1. create-beads-bridge-skill-file** (01-create-beads-bridge-skill-file)

## Plan Section

### 3. Create agent_hive.json config example

**Depends on**: 1

**Files:**
- Create: `docs/hive-bridge-setup.md`

**What to do**:
- Document setup steps:
  1. Ensure Beads Village MCP server is in `.mcp.json`
  2. Copy skill file to `~/.config/opencode/skills/beads-bridge/SKILL.md`
  3. Add to `~/.config/opencode/agent_hive.json`:
     ```json
     {
       "agents": {
         "forager-worker": { "autoLoadSkills": ["beads-bridge"] },
         "hive-master": { "skills": ["beads-bridge"] }
       }
     }
     ```
  4. Verify: `hive_skill("beads-bridge")` returns content
- Include troubleshooting for Windows lock issues

**Must NOT do**: Modify agent-hive config directly. Assume specific agent-hive version.

**Verify**:
- [ ] Doc exists and is readable
- [ ] Config example is valid JSON
- [ ] Setup steps are numbered and actionable

## Task Type

greenfield

## Context

## research-findings

# Beads-Hive Bridge Research

## Agent Hive Extension Points (without source modification)
1. Custom skills on disk: `~/.config/opencode/skills/<id>/SKILL.md`
2. `autoLoadSkills` in `~/.config/opencode/agent_hive.json`
3. OpenCode MCP config merging (Hive merges builtins into existing opencodeConfig.mcp)
4. Per-agent config (model, variant, skills, hook_cadence)
5. NOT supported: custom hooks, custom MCP via agent_hive.json, prompt overrides

## Agent Hive Lock Mechanism
- File: `packages/hive-core/src/utils/paths.ts`
- Uses `O_CREAT | O_EXCL | O_WRONLY` for exclusive lock files
- Lock file = `{filePath}.lock` (e.g., `status.json.lock`)
- Stale detection: mtime-based, TTL 30s default
- Issue #45: ENOENT on Windows when dir doesn't exist yet
- PR #47: Fixed by ensuring parent dir + retry on ENOENT + lock-first read-modify-write
- Remaining risk: NTFS file handle hold can leave stale .lock files beyond TTL

## Beads Village Lock Mechanism (superior for this use case)
- File: `beads_village/tools/reservations.py`
- Uses `O_CREAT | O_EXCL` for atomic reservation creation
- Reservation = JSON file with path, agent, reason, expiry timestamp
- Stale cleanup: JSON-based TTL, auto-cleanup on every `reservations()` and `reserve()` call
- No dependency on file handle — timestamp in JSON is the truth
- Temp file + `os.replace()` for safe overwrites
- Cross-agent awareness: checks all reservations before granting

## User Constraints
1. Do NOT modify agent-hive source — survive updates
2. Bridge must be optional — Beads Village stable without it
3. Beads Village lock should supplement/replace Hive native lock for Windows reliability

## Architecture Decision
- SKILL.md in `~/.config/opencode/skills/beads-bridge/` — instructs agents
- Optional bridge tools in `beads_village/tools/hive_bridge.py` — convenience wrappers
- Bridge tools only registered when `.hive/` directory exists
- Core 21 tools unaffected

## Completed Tasks

- 01-create-beads-bridge-skill-file: Created `~/.config/opencode/skills/beads-bridge/SKILL.md` with YAML frontmatter (name: beads-bridge, description) and comprehensive agent instructions. Covers all 5 lifecycle hooks (worktree start, file editing, task completion, blocked state, resume), reserve/release patterns (basic, incremental, selective), messaging patterns (broadcast, directed, threaded), conflict resolution decision tree, and recovery instructions (stale locks, lost state, database repair). Includes tool availability check section so agents gracefully degrade when Beads tools are absent. Verified: file exists, frontmatter correct, 0 agent-hive source references.
- 02-add-optional-hive-bridge-tools-to-beads-village: Created `beads_village/tools/hive_bridge.py` with `is_hive_active()`, `tool_hive_lock()`, `tool_hive_unlock()`, `tool_hive_status_bridge()`, and `get_bridge_tools()`. Updated `beads_village/tools/__init__.py` to conditionally register 3 bridge tools when `.hive/` directory exists. Added `tests/test_hive_bridge.py` with 15 tests covering all functions and registration logic. Verification: 79/79 tests pass, TOOLS==21 without .hive, TOOLS==24 with .hive.
