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