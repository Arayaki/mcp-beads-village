# Task: 03-fix-sync-cleanup-commands--command-translation

## Feature: fix-issues-deep-dive

## Dependencies

- **2. remove-daemon-client-and-create-cli-backend-abstraction** (02-remove-daemon-client-and-create-cli-backend-abstraction)

## Plan Section

### 3. Fix sync, cleanup commands + command translation

**Depends on**: 2

**Files:**
- Modify: `beads_village/cli_backend.py`
- Modify: `beads_village/server.py` — update tool_sync, tool_cleanup
- Test: `tests/test_cli_backend.py`

**What to do**:
- Step 1: Write 3 failing tests
  ```python
  def test_translate_sync_bd():
      b = BeadsBackend(BackendType.BD, "/tmp")
      cmds = b.translate_sync()
      assert cmds == [["bd", "dolt", "pull"], ["bd", "dolt", "push"]]

  def test_translate_sync_br():
      b = BeadsBackend(BackendType.BR, "/tmp")
      cmds = b.translate_sync()
      assert cmds == [["br", "sync"]]

  def test_translate_cleanup_bd():
      b = BeadsBackend(BackendType.BD, "/tmp")
      cmd = b.translate_cleanup(days=2)
      assert cmd == ["bd", "admin", "cleanup", "--older-than", "2d", "--json"]

  def test_translate_cleanup_br():
      b = BeadsBackend(BackendType.BR, "/tmp")
      cmd = b.translate_cleanup(days=3)
      assert cmd == ["br", "admin", "cleanup", "--older-than", "3d", "--json"]
  ```
- Step 2: Run → verify FAIL (methods may not exist yet or return wrong values)
- Step 3: Implement/update `translate_sync()` and `translate_cleanup()` in cli_backend.py
- Step 4: Update `tool_sync()` to use `_get_backend().translate_sync()` — run each command via subprocess
- Step 5: Update `tool_cleanup()` to use `_get_backend().translate_cleanup(days)` — run via subprocess
- Step 6: Run all tests → PASS: `python -m pytest tests/test_cli_backend.py -v`
- Step 7: Commit

**Must NOT do**: Expose Dolt-specific tools as separate MCP tools.

**Verify**:
- [ ] `python -m pytest tests/test_cli_backend.py -v` → all PASS (now ~11 tests)
- [ ] No call to bare `bd sync` remains in codebase: `tilth "bd.*sync" --scope beads_village` → only new translate calls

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


## Completed Tasks

- 01-extract-state-config-and-helpers-into-separate-modules: Created `beads_village/helpers.py` (j, path_hash, to_posix_path, normalize_path, ensure_dir) and `beads_village/state.py` (State dataclass, S global, AGENT/WS/TEAM/BEADS_VILLAGE_BASE config, directory getters). Updated `server.py` to import from new modules, using `_state.WS`/`_state.TEAM` for mutable globals. Added `tests/test_helpers.py` with 5 passing tests (TDD red-green verified). Server TOOLS count verified at 21, all pre-existing tests unaffected.
- 02-remove-daemon-client-and-create-cli-backend-abstraction: Created `beads_village/cli_backend.py` with `BackendType` enum (BD/BR), `detect_backend()` (auto-detects bd/br with env override), and `BeadsBackend` class (wraps subprocess CLI calls). Deleted `beads_village/bd_daemon_client.py` (427 lines of dead daemon code). Updated `server.py` imports and replaced `bd_sync`/`bd`/`_get_daemon_client`/`_bd_via_daemon` (~220 lines) with a 16-line backend wrapper using `_get_backend()`. TDD verified: 7/7 tests pass, TOOLS count=21, zero daemon references remain.
