# Task: 01-extract-state-config-and-helpers-into-separate-modules

## Feature: fix-issues-deep-dive

## Dependencies

_None_

## Plan Section

### 1. Extract state, config, and helpers into separate modules

**Depends on**: none

**Files:**
- Create: `beads_village/state.py`
- Create: `beads_village/helpers.py`
- Modify: `beads_village/server.py:1-100,269-415` — move code out
- Test: `tests/test_helpers.py`

**What to do**:
- Step 1: Write failing tests for helper functions
  ```python
  # tests/test_helpers.py
  import pytest
  from beads_village.helpers import j, path_hash, normalize_path, to_posix_path

  def test_j_compact_json():
      assert j({"a": 1}) == '{"a":1}'

  def test_path_hash_deterministic():
      assert path_hash("src/foo.py") == path_hash("src/foo.py")
      assert len(path_hash("src/foo.py")) == 12

  def test_normalize_path_relative():
      result = normalize_path("src/foo.py")
      assert "/" in result  # POSIX format

  def test_normalize_path_traversal_blocked():
      with pytest.raises(ValueError, match="outside workspace"):
          normalize_path("../../etc/passwd")

  def test_to_posix_path():
      assert to_posix_path("src\\foo\\bar.py") == "src/foo/bar.py"
  ```
- Step 2: Run → verify FAIL: `python -m pytest tests/test_helpers.py -v`
  - Expected: `ModuleNotFoundError: No module named 'beads_village.helpers'`
- Step 3: Create `beads_village/helpers.py` — extract from server.py:
  - `j()` (line ~313)
  - `path_hash()` (~317)
  - `to_posix_path()` (~321)
  - `normalize_path()` (~329)
  - `ensure_dir()` (~269)
- Step 4: Create `beads_village/state.py` — extract from server.py:
  - `State` dataclass (~70-86), `S = State()` global
  - `AGENT`, `WS`, `TEAM` globals (~60-68), `BEADS_VILLAGE_BASE` (~46-50)
  - Directory getters: `_get_team_mail_dir`, `_get_team_registry_dir`, `get_available_teams`, `global_mail_dir`, `agent_registry_dir`, `mail_dir`, `reservation_dir`
- Step 5: Update `server.py` to import from new modules
- Step 6: Run tests → verify PASS: `python -m pytest tests/test_helpers.py -v`
- Step 7: Verify server still works: `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → `21`
- Step 8: Commit

**Must NOT do**: Change any function behavior. Move tool functions yet.

**Verify**:
- [ ] `python -m pytest tests/test_helpers.py -v` → 5 tests PASS
- [ ] `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → 21

---

## Task Type

modification

## Context

## research-findings

# Research Findings Summary

## 1. Beads Go (bd) v0.59.0 — BREAKING CHANGES

**Current state diverges SIGNIFICANTLY from what mcp-beads-village assumes:**

| What changed | Impact on mcp-beads-village |
|---|---|
| **Daemon REMOVED entirely** | `bd_daemon_client.py` is dead code for current beads |
| **SQLite backend REMOVED** | Dolt is now the only backend |
| **`bd sync` is deprecated/no-op** | Our `tool_sync()` calling `bd sync` does nothing useful |
| **`bd cleanup` → `bd admin cleanup`** | Our `tool_cleanup()` command is wrong |
| **`bd stats` removed** | Daemon client maps to non-existent command |
| **JSONL is import/export only** | No longer primary sync mechanism |
| **Sync is Dolt push/pull** | Need `bd dolt push` / `bd dolt pull` |
| **`bd list --tree` is default** | Display changes |
| **Many new flags/features** | Not exposed by mcp-beads-village |

**Source**: https://github.com/steveyegge/beads, CHANGELOG 0.51-0.59

## 2. Beads Rust (br) — Alternative Backend

**Repo**: https://github.com/Dicklesworthstone/beads_rust
**Binary**: `br` (not `bd`)
**Architecture**: Classic SQLite + JSONL (frozen at older model)

Key differences from Go `bd`:
- NO daemon (direct CLI only)
- JSONL format compatible with classic beads
- Explicit sync: `br sync --flush-only`, `br sync --import-only`
- No auto-commit, no hooks
- Git operations are manual
- Windows via WSL only

**Compatibility with mcp-beads-village**: High for core ops (create, list, show, update, close, ready, dep). Would need CLI adapter layer.

## 3. MCP Agent Mail

**Repo**: https://github.com/Dicklesworthstone/mcp_agent_mail
**Model**: Richer email-like messaging with registered identities, threads, attachments
**Key difference**: Advisory reservations (not hard locks)

**Compatibility recommendation**: 
- Adopt thread_id = beads issue ID convention
- Compatible message envelope fields
- Don't adopt advisory lock semantics (keep hard locks)

## Critical Discovery: mcp-beads-village is OUTDATED

The daemon client, sync mechanism, cleanup command, and several assumptions are based on an older version of beads that no longer exists. This needs major updates.


---

## user-requirements

# User Requirements

## Scope
- Fix ALL issues found in deep-dive (critical, medium, minor)
- Full refactor server.py into modules
- Add comprehensive tests (TDD approach)
- Clone beads (Go), beads-rust, and agent-mail repos for context
- Upgrade to support BOTH beads (Go CLI) and beads-rust
- Fix version mismatch (npm 1.3.3 vs pyproject 1.3.0)

## Approach
- TDD: Red → Green → Refactor
- Full: fix + refactor + tests

## Key additions beyond original issues
1. Support beads-rust as alternative backend
2. Clone external repos for accurate context
3. Comprehensive test coverage for server.py

