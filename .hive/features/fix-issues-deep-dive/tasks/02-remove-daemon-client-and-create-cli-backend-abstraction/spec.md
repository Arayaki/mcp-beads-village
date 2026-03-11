# Task: 02-remove-daemon-client-and-create-cli-backend-abstraction

## Feature: fix-issues-deep-dive

## Dependencies

- **1. extract-state-config-and-helpers-into-separate-modules** (01-extract-state-config-and-helpers-into-separate-modules)

## Plan Section

### 2. Remove daemon client and create CLI backend abstraction

**Depends on**: 1

**Files:**
- Delete: `beads_village/bd_daemon_client.py`
- Create: `beads_village/cli_backend.py`
- Modify: `beads_village/server.py` — replace daemon imports and `bd()` function
- Test: `tests/test_cli_backend.py`

**What to do**:
- Step 1: Write 7 failing tests (enum, detect_bd, detect_br_fallback, detect_none_raises, detect_env_override, run_json, run_error)
- Step 2: Run → FAIL
- Step 3: Create `beads_village/cli_backend.py` with `BackendType` enum, `detect_backend()`, `BeadsBackend` class
- Step 4: Delete `beads_village/bd_daemon_client.py`
- Step 5: Update `server.py` — remove daemon code, replace `bd()` with backend wrapper
- Step 6: Run tests → PASS
- Step 7: Commit

**Must NOT do**: Change MCP tool signatures.

**Verify**:
- [ ] `python -m pytest tests/test_cli_backend.py -v` → 7 tests PASS
- [ ] `bd_daemon_client.py` deleted
- [ ] `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → 21
- [ ] `tilth "bd_daemon_client" --scope beads_village` → 0 matches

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
