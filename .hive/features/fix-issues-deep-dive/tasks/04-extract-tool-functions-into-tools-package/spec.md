# Task: 04-extract-tool-functions-into-tools-package

## Feature: fix-issues-deep-dive

## Dependencies

- **1. extract-state-config-and-helpers-into-separate-modules** (01-extract-state-config-and-helpers-into-separate-modules)
- **2. remove-daemon-client-and-create-cli-backend-abstraction** (02-remove-daemon-client-and-create-cli-backend-abstraction)
- **3. fix-sync-cleanup-commands--command-translation** (03-fix-sync-cleanup-commands--command-translation)

## Plan Section

### 4. Extract tool functions into tools/ package

**Depends on**: 1, 2, 3

**Files:**
- Create: `beads_village/tools/__init__.py`
- Create: `beads_village/tools/lifecycle.py` — tool_init, tool_claim, tool_done
- Create: `beads_village/tools/issues.py` — tool_add, tool_assign, tool_ls, tool_show
- Create: `beads_village/tools/reservations.py` — tool_reserve, tool_release, tool_reservations + helpers
- Create: `beads_village/tools/messaging.py` — tool_msg, tool_inbox + mail helpers
- Create: `beads_village/tools/maintenance.py` — tool_sync, tool_cleanup, tool_doctor, tool_status
- Create: `beads_village/tools/bv_tools.py` — bv_insights, bv_plan, bv_priority, bv_diff, village_tui
- Modify: `beads_village/server.py` — slim to TOOLS registry + handle_request + run_server

**What to do**:
- Step 1: Create `beads_village/tools/__init__.py` with all tool function imports
- Step 2: Extract each group (copy → update imports → delete from server.py):
  - 2a: Extract lifecycle tools (tool_init, tool_claim, tool_done)
  - 2b: Extract issue tools (tool_add, tool_assign, tool_ls, tool_show)
  - 2c: Extract reservation tools + helpers (try_atomic_reserve, cleanup_expired, get_active_reservations, check_reservation_conflict, tool_reserve, tool_release, tool_reservations)
  - 2d: Extract messaging tools + helpers (send_msg, recv_msgs, tool_msg, tool_inbox)
  - 2e: Extract maintenance tools (tool_sync, tool_cleanup, tool_doctor, tool_status)
  - 2f: Extract bv tools (tool_bv_insights, etc., tool_village_tui, _get_bv)
- Step 3: Update TOOLS dict in server.py to import from `beads_village.tools`
- Step 4: After EACH extraction step (2a-2f), verify:
  - `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → 21
  - `python -m pytest tests/ -v` → all existing tests PASS
- Step 5: Final line count check: `wc -l beads_village/server.py` → < 250
- Step 6: Commit

**Must NOT do**: Change any function behavior. Rename any function. Change TOOLS registry keys.

**Regression verification** (proves behavioral equivalence):
- [ ] `python -m pytest tests/ -v` → all existing tests PASS (helpers, cli_backend, bv_manager)
- [ ] `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → 21
- [ ] `python -c "from beads_village.server import handle_request; import asyncio; r=asyncio.run(handle_request({'method':'tools/list','id':1,'params':{}})); print(len(r['result']['tools']))"` → 21
- [ ] server.py < 250 lines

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
- 03-fix-sync-cleanup-commands--command-translation: Added `translate_sync()` and `translate_cleanup(days)` to `BeadsBackend` in `cli_backend.py` — BD uses `dolt pull/push` for sync and `admin cleanup` for cleanup; BR uses `br sync` and `br admin cleanup`. Updated `tool_sync()` and `tool_cleanup()` in `server.py` to use these translate methods with direct subprocess calls instead of the old `bd("sync")`/`bd("cleanup", "--days", ...)` patterns. TDD verified: 4 new tests written, watched fail (AttributeError), then implemented to pass. All 11 tests in test_cli_backend.py pass.
