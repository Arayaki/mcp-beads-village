# Task: 07-fix-version-mismatch-and-minor-issues

## Feature: fix-issues-deep-dive

## Dependencies

- **2. remove-daemon-client-and-create-cli-backend-abstraction** (02-remove-daemon-client-and-create-cli-backend-abstraction)
- **6. upgrade-messaging-with-agent-mail-concepts** (06-upgrade-messaging-with-agent-mail-concepts)

## Plan Section

### 7. Fix version mismatch and minor issues

**Depends on**: 2, 6

**Files:**
- Modify: `pyproject.toml:3` — version → "1.4.0"
- Modify: `package.json:3` — version → "1.4.0"
- Modify: `beads_village/bv_manager.py:46-52` — fix version regex
- Test: `tests/test_bv_manager.py`

**What to do**:
- Step 1: Write failing test for bv v2 validation
  ```python
  def test_is_valid_bv_v2():
      """Should accept bv v2.0.0"""
      with patch("subprocess.run") as mock:
          mock.return_value = MagicMock(returncode=0, stdout="bv v2.0.0")
          manager = BvManager("/tmp")
          assert manager._is_valid_bv("/usr/bin/bv") is True

  def test_is_valid_bv_rejects_wrong_binary():
      """Should reject non-bv binary output"""
      with patch("subprocess.run") as mock:
          mock.return_value = MagicMock(returncode=0, stdout="python 3.11.0")
          manager = BvManager("/tmp")
          assert manager._is_valid_bv("/usr/bin/python") is False
  ```
- Step 2: Run → verify FAIL for v2 test
- Step 3: Fix `_is_valid_bv()` with regex: `re.match(r'bv\s+(v(ersion\s+)?)?\d+\.\d+', output, re.IGNORECASE)`
- Step 4: Update pyproject.toml version to "1.4.0"
- Step 5: Update package.json version to "1.4.0"
- Step 6: Run tests → PASS
- Step 7: Commit

**Must NOT do**: Add pywin32 as required dependency.

**Verify**:
- [ ] `python -m pytest tests/test_bv_manager.py -v` → all PASS
- [ ] `python -c "import json; print(json.load(open('package.json'))['version'])"` → "1.4.0"
- [ ] Version in pyproject.toml matches package.json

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
- 04-extract-tool-functions-into-tools-package: Created `beads_village/tools/` package with 6 modules: `lifecycle.py` (tool_init, tool_claim, tool_done + register_agent + backend helpers), `issues.py` (tool_add, tool_assign, tool_ls, tool_show), `reservations.py` (tool_reserve, tool_release, tool_reservations + try_atomic_reserve, cleanup_expired, get_active_reservations, check_reservation_conflict), `messaging.py` (tool_msg, tool_inbox + send_msg, recv_msgs), `maintenance.py` (tool_sync, tool_cleanup, tool_doctor, tool_status + agent heartbeat/discovery helpers), `bv_tools.py` (bv_insights, bv_plan, bv_priority, bv_diff, village_tui + _get_bv). TOOLS registry moved to `tools/__init__.py`, server.py slimmed to 153 lines (handle_request + run_server only). Verified: TOOLS=21, tools/list=21, all 30 pre-existing passing tests still pass, server.py < 250 lines.
- 05-fix-toctou-race-condition-in-reservations: Fixed TOCTOU race in `try_atomic_reserve()` by replacing `os.path.exists()` check-then-write with `os.open(O_CREAT|O_EXCL|O_WRONLY)` for atomic new-file creation. Extracted `_write_reservation()` helper for the tempfile+replace pattern used when overwriting expired/same-agent reservations. Added `tests/test_reservations.py` with 4 TDD tests (new_succeeds, conflict_different_agent, expired_overwrite, same_agent_refresh) — all pass. Full suite: 34 passed, 2 pre-existing failures in test_bv_manager.py (unrelated).
- 06-upgrade-messaging-with-agent-mail-concepts: Created `beads_village/messaging.py` with `MessageEnvelope` dataclass, `create_envelope()`, `envelope_to_dict()`, and `cleanup_messages(days, directory)`. Updated `beads_village/tools/messaging.py` to use the new module — `send_msg` now accepts `cc` and `ack_required`, `recv_msgs` accepts `thread` for filtering, both tool functions pass through the new params. Updated TOOLS registry in `tools/__init__.py` adding `cc`, `ack_required` to msg schema and `thread` to inbox schema. TDD verified: 9/9 tests pass in `tests/test_messaging.py` (basic, thread, cc×2, ack×2, inbox_filter, cleanup, envelope_fields). TOOLS count=21, backward compat confirmed.
