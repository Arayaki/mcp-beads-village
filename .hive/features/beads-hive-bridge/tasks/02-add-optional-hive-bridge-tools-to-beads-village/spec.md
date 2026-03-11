# Task: 02-add-optional-hive-bridge-tools-to-beads-village

## Feature: beads-hive-bridge

## Dependencies

_None_

## Plan Section

### 2. Add optional hive bridge tools to Beads Village

**Depends on**: none

**Files:**
- Create: `beads_village/tools/hive_bridge.py`
- Modify: `beads_village/tools/__init__.py`
- Test: `tests/test_hive_bridge.py`

**What to do**:
- Step 1: Write tests for bridge tools:
  ```python
  # tests/test_hive_bridge.py
  def test_is_hive_active_true(tmp_path):
      hive_dir = tmp_path / ".hive"
      hive_dir.mkdir()
      assert is_hive_active(str(tmp_path)) is True

  def test_is_hive_active_false(tmp_path):
      assert is_hive_active(str(tmp_path)) is False

  def test_bridge_tools_registered_when_hive_active():
      # With .hive/ present, bridge tools should appear
      ...

  def test_bridge_tools_hidden_when_no_hive():
      # Without .hive/, only core 21 tools
      ...
  ```
- Step 2: Create `beads_village/tools/hive_bridge.py` with:
  - `is_hive_active(ws: str) -> bool` — checks `.hive/` directory
  - `tool_hive_lock(args)` — reserve files from Hive task spec context
  - `tool_hive_unlock(args)` — release all Hive-related reservations
  - `tool_hive_status_bridge(args)` — combined Hive + Beads status view
- Step 3: Update `__init__.py` — conditionally register bridge tools using lazy detection
- Step 4: Run tests → PASS
- Step 5: Verify core tools unaffected: `len(TOOLS) >= 21`

**Must NOT do**: Import from agent-hive packages. Make bridge tools mandatory. Change core tool behavior.

**Verify**:
- [ ] `python -m pytest tests/test_hive_bridge.py -v` → all PASS
- [ ] Without `.hive/`: `len(TOOLS) == 21`
- [ ] With `.hive/`: `len(TOOLS) == 24` (21 + 3 bridge tools)
- [ ] `python -m pytest tests/ -v` → all existing tests PASS

---

## Task Type

modification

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
