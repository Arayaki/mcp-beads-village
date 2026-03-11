# Beads-Hive Bridge: Optional Integration Layer

## Discovery

### Original Request
- Integrate Beads Village with Agent Hive without modifying agent-hive source
- Use Beads Village's atomic reservation system as supplemental lock layer for Hive workflows
- Fix Windows stale lock issues by providing a more robust alternative
- Bridge must be optional — core 21 tools unaffected

### Interview Summary
- **Constraint 1**: No agent-hive source modifications — must survive updates
- **Constraint 2**: Bridge is optional — Beads Village stable without it
- **Constraint 3**: Beads Village locks should supplement Hive native locks on Windows

### Research Findings
- Agent Hive Issue #45 / PR #47: ENOENT on Windows when creating `status.json.lock`
- Agent Hive lock: `O_CREAT|O_EXCL` on `.lock` sidecar files, 30s stale TTL, mtime-based
- Beads Village lock: `O_CREAT|O_EXCL` on reservation JSON, timestamp-in-JSON TTL, auto-cleanup
- Extension points: custom skills on disk, `autoLoadSkills` config, MCP config merging
- Skill file format: YAML frontmatter + markdown body in `~/.config/opencode/skills/<id>/SKILL.md`

---

## Non-Goals
- Modifying agent-hive source code
- Full bidirectional task sync (Hive tasks ↔ Beads issues)
- Replacing Hive's worktree management (git worktree add/remove)
- Auto-creating Beads issues from Hive plan tasks
- Real-time event bridge between the two systems

## Ghost Diffs (Rejected Alternatives)
- **Full sync bridge**: Too complex, creates dual source-of-truth problem
- **Monkey-patching agent-hive at runtime**: Fragile, breaks on updates
- **Custom OpenCode hook**: Not supported by agent-hive extension API
- **Forking agent-hive**: Maintenance burden, diverges from upstream

---

## Tasks

### 1. Create beads-bridge skill file

**Depends on**: none

**Files:**
- Create: `~/.config/opencode/skills/beads-bridge/SKILL.md`

**What to do**:
- Create skill file with YAML frontmatter (name: beads-bridge, description)
- Write instructions for agents on when and how to use Beads Village tools during Hive workflows
- Cover lifecycle hooks: worktree start, file editing, task completion, blocked state
- Include reserve/release patterns, messaging patterns, and recovery instructions
- Verify skill loads: manually check `hive_skill("beads-bridge")` returns content

**Must NOT do**: Reference internal agent-hive APIs. Assume Beads tools are always available.

**Verify**:
- [ ] File exists at `~/.config/opencode/skills/beads-bridge/SKILL.md`
- [ ] YAML frontmatter has `name: beads-bridge` and `description:`
- [ ] Skill body includes reserve/release/msg/inbox instructions
- [ ] No agent-hive source references

---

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
