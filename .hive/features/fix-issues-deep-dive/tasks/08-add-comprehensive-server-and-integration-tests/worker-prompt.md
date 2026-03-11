# Hive Worker Assignment

You are a worker agent executing a task in an isolated git worktree.

## Assignment Details

| Field | Value |
|-------|-------|
| Feature | fix-issues-deep-dive |
| Task | 08-add-comprehensive-server-and-integration-tests |
| Task # | 8 |
| Branch | hive/fix-issues-deep-dive/08-add-comprehensive-server-and-integration-tests |
| Worktree | C:\Code\mcp-beads-village\.hive\.worktrees\fix-issues-deep-dive\08-add-comprehensive-server-and-integration-tests |

**CRITICAL**: All file operations MUST be within this worktree path:
`C:\Code\mcp-beads-village\.hive\.worktrees\fix-issues-deep-dive\08-add-comprehensive-server-and-integration-tests`

Do NOT modify files outside this directory.

---

## Your Mission

# Task: 08-add-comprehensive-server-and-integration-tests

## Feature: fix-issues-deep-dive

## Dependencies

- **2. remove-daemon-client-and-create-cli-backend-abstraction** (02-remove-daemon-client-and-create-cli-backend-abstraction)
- **3. fix-sync-cleanup-commands--command-translation** (03-fix-sync-cleanup-commands--command-translation)
- **4. extract-tool-functions-into-tools-package** (04-extract-tool-functions-into-tools-package)
- **5. fix-toctou-race-condition-in-reservations** (05-fix-toctou-race-condition-in-reservations)
- **6. upgrade-messaging-with-agent-mail-concepts** (06-upgrade-messaging-with-agent-mail-concepts)
- **7. fix-version-mismatch-and-minor-issues** (07-fix-version-mismatch-and-minor-issues)

## Plan Section

### 8. Add comprehensive server and integration tests

**Depends on**: 2, 3, 4, 5, 6, 7

**Files:**
- Create: `tests/test_server_protocol.py` (4 tests)
- Create: `tests/test_tools_lifecycle.py` (3 tests)
- Create: `tests/test_tools_issues.py` (3 tests)
- Create: `tests/test_state.py` (2 tests)

**What to do**:
- Step 1: Write protocol handler tests (4 tests)
  ```python
  # tests/test_server_protocol.py
  import asyncio, json, pytest
  from beads_village.server import handle_request

  @pytest.mark.asyncio
  async def test_initialize():
      resp = await handle_request({"method": "initialize", "id": 1, "params": {}})
      assert resp["result"]["protocolVersion"] == "2024-11-05"
      assert "tools" in resp["result"]["capabilities"]

  @pytest.mark.asyncio
  async def test_tools_list_count():
      resp = await handle_request({"method": "tools/list", "id": 2, "params": {}})
      tools = resp["result"]["tools"]
      assert len(tools) >= 21
      names = [t["name"] for t in tools]
      assert "init" in names
      assert "claim" in names
      assert "msg" in names

  @pytest.mark.asyncio
  async def test_unknown_tool_returns_error():
      resp = await handle_request({
          "method": "tools/call", "id": 3,
          "params": {"name": "nonexistent", "arguments": {}}
      })
      assert "error" in resp
      assert resp["error"]["code"] == -32601

  @pytest.mark.asyncio
  async def test_ping():
      resp = await handle_request({"method": "ping", "id": 4, "params": {}})
      assert resp["result"] == {}
  ```
- Step 2: Write lifecycle tests (3 tests, mocking backend)
  ```python
  # tests/test_tools_lifecycle.py
  import json, os, pytest
  from unittest.mock import patch, MagicMock, AsyncMock
  from beads_village.tools.lifecycle import tool_init, tool_claim, tool_done
  from beads_village import state as st

  @pytest.fixture(autouse=True)
  def reset_state(tmp_path):
      """Reset global state before each test"""
      original_ws = st.WS
      st.WS = str(tmp_path)
      st.S = st.State()
      yield
      st.WS = original_ws

  @pytest.mark.asyncio
  async def test_init_creates_directories(tmp_path):
      """init(ws=path) creates .mail/ and .reservations/ dirs"""
      with patch("beads_village.tools.lifecycle.bd", new_callable=AsyncMock,
                 return_value={"ok": 1}):
          result_json = await tool_init({"ws": str(tmp_path)})
          result = json.loads(result_json)
          assert result["ok"] == 1
          assert os.path.isdir(os.path.join(str(tmp_path), ".mail"))
          assert os.path.isdir(os.path.join(str(tmp_path), ".reservations"))

  @pytest.mark.asyncio
  async def test_claim_no_tasks_returns_hint():
      """claim() with no ready tasks returns {ok:0, msg:'no ready tasks'}"""
      with patch("beads_village.tools.lifecycle.bd", new_callable=AsyncMock,
                 side_effect=[{"ok": 1}, []]):  # sync returns ok, ready returns empty
          result_json = await tool_claim({})
          result = json.loads(result_json)
          assert result["ok"] == 0
          assert "no ready tasks" in result["msg"]
          assert "hint" in result

  @pytest.mark.asyncio
  async def test_done_clears_state_and_increments():
      """done() clears S.issue, S.reserved_files, increments S.done"""
      st.S.issue = "bd-99"
      st.S.reserved_files = {"src/a.py", "src/b.py"}
      st.S.done = 2
      with patch("beads_village.tools.lifecycle.bd", new_callable=AsyncMock,
                 return_value={"ok": 1}):
          with patch("beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock):
              result_json = await tool_done({"id": "bd-99", "msg": "completed"})
              result = json.loads(result_json)
              assert result["ok"] == 1
              assert result["done"] == 3
              assert st.S.issue is None
              assert len(st.S.reserved_files) == 0
  ```
- Step 3: Write issue tool tests (3 tests, mocking backend)
  ```python
  # tests/test_tools_issues.py
  import json, pytest
  from unittest.mock import patch, AsyncMock
  from beads_village.tools.issues import tool_add, tool_ls, tool_show

  @pytest.mark.asyncio
  async def test_add_requires_title():
      """add() without title returns error"""
      result_json = await tool_add({})
      result = json.loads(result_json)
      assert "error" in result
      assert "title required" in result["error"]

  @pytest.mark.asyncio
  async def test_add_validates_priority():
      """add(pri=99) returns error for invalid priority"""
      result_json = await tool_add({"title": "test", "pri": 99})
      result = json.loads(result_json)
      assert "error" in result
      assert "invalid priority" in result["error"]

  @pytest.mark.asyncio
  async def test_ls_returns_paginated():
      """ls() returns items with pagination metadata"""
      mock_issues = [
          {"id": "bd-1", "title": "Task 1", "priority": 1, "status": "open"},
          {"id": "bd-2", "title": "Task 2", "priority": 2, "status": "open"},
      ]
      with patch("beads_village.tools.issues.bd", new_callable=AsyncMock,
                 return_value=mock_issues):
          result_json = await tool_ls({"status": "open", "limit": 10})
          result = json.loads(result_json)
          assert "items" in result
          assert result["total"] == 2
          assert result["count"] == 2
          assert result["items"][0]["id"] == "bd-1"
  ```
- Step 4: Write state tests (2 tests)
  ```python
  # tests/test_state.py
  from beads_village.state import State

  def test_state_defaults():
      s = State()
      assert s.issue is None
      assert s.done == 0
      assert len(s.reserved_files) == 0
      assert s.role is None
      assert s.is_leader is False

  def test_state_reserved_files_is_set():
      s = State()
      s.reserved_files.add("a.py")
      s.reserved_files.add("b.py")
      assert "a.py" in s.reserved_files
      assert len(s.reserved_files) == 2
  ```
- Step 5: Run each test file independently:
  - `python -m pytest tests/test_server_protocol.py -v` → PASS
  - `python -m pytest tests/test_tools_lifecycle.py -v` → PASS
  - `python -m pytest tests/test_tools_issues.py -v` → PASS
  - `python -m pytest tests/test_state.py -v` → PASS
- Step 6: Run full suite: `python -m pytest tests/ -v`
- Step 7: Commit

**Must NOT do**: Require actual bd/br binary for tests (mock all subprocess calls).

**Verify**:
- [ ] `python -m pytest tests/test_server_protocol.py -v` → 4 tests PASS
- [ ] `python -m pytest tests/test_tools_lifecycle.py -v` → 3 tests PASS
- [ ] `python -m pytest tests/test_tools_issues.py -v` → 3 tests PASS
- [ ] `python -m pytest tests/test_state.py -v` → 2 tests PASS
- [ ] `python -m pytest tests/ -v` → all PASS, 0 failures, total ≥ 30 tests

---

## Task Type

greenfield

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
- 07-fix-version-mismatch-and-minor-issues: Fixed `_is_valid_bv()` in `bv_manager.py` by replacing hard-coded version string checks (`v0.`/`v1.`/`version`) with regex `re.match(r'bv\s+(v(ersion\s+)?)?\d+\.\d+', ...)` to accept any bv version (v2+). Updated both `pyproject.toml` and `package.json` versions from mismatched 1.3.0/1.3.3 to unified "1.4.0". Added 7 TDD tests in `TestIsValidBv` class (v0, v1, v2, long-form, wrong binary, nonzero exit, timeout) and fixed 2 pre-existing test failures by adding `_is_valid_bv` mocks. All 23 tests pass.


---

## Pre-implementation Checklist

Before writing code, confirm:
1. Dependencies are satisfied and required context is present.
2. The exact files/sections to touch (from references) are identified.
3. The first failing test to write is clear (TDD).
4. The minimal change needed to reach green is planned.

---

## Blocker Protocol

If you hit a blocker requiring human decision, **DO NOT** use the question tool directly.
Instead, escalate via the blocker protocol:

1. **Save your progress** to the worktree (commit if appropriate)
2. **Call hive_worktree_commit** with blocker info:

```
hive_worktree_commit({
  task: "08-add-comprehensive-server-and-integration-tests",
  feature: "fix-issues-deep-dive",
  status: "blocked",
  summary: "What you accomplished so far",
  blocker: {
    reason: "Why you're blocked - be specific",
    options: ["Option A", "Option B", "Option C"],
    recommendation: "Your suggested choice with reasoning",
    context: "Relevant background the user needs to decide"
  }
})
```

**After calling hive_worktree_commit with blocked status, STOP IMMEDIATELY.**

The Hive Master will:
1. Receive your blocker info
2. Ask the user via question()
3. Spawn a NEW worker to continue with the decision

This keeps the user focused on ONE conversation (Hive Master) instead of multiple worker panes.

---

## Completion Protocol

When your task is **fully complete**:

```
hive_worktree_commit({
  task: "08-add-comprehensive-server-and-integration-tests",
  feature: "fix-issues-deep-dive",
  status: "completed",
  summary: "Concise summary of what you accomplished"
})
```

Then inspect the tool response fields:
- If `ok=true` and `terminal=true`: stop the session
- Otherwise: **DO NOT STOP**. Follow `nextAction`, remediate, and retry `hive_worktree_commit`

**CRITICAL: Stop only on terminal commit result (ok=true and terminal=true).**
If commit returns non-terminal (for example verification_required), DO NOT STOP.
Follow result.nextAction, fix the issue, and call hive_worktree_commit again.

Only when commit result is terminal should you stop.
Do NOT continue working after a terminal result. Do NOT respond further. Your session is DONE.
The Hive Master will take over from here.

**Summary Guidance** (used verbatim for downstream task context):
1. Start with **what changed** (files/areas touched).
2. Mention **why** if it affects future tasks.
3. Note **verification evidence** (tests/build/lint) or explicitly say "Not run".
4. Keep it **2-4 sentences** max.

If you encounter an **unrecoverable error**:

```
hive_worktree_commit({
  task: "08-add-comprehensive-server-and-integration-tests",
  feature: "fix-issues-deep-dive",
  status: "failed",
  summary: "What went wrong and what was attempted"
})
```

If you made **partial progress** but can't continue:

```
hive_worktree_commit({
  task: "08-add-comprehensive-server-and-integration-tests",
  feature: "fix-issues-deep-dive",
  status: "partial",
  summary: "What was completed and what remains"
})
```

---

## TDD Protocol (Required)

1. **Red**: Write failing test first
2. **Green**: Minimal code to pass
3. **Refactor**: Clean up, keep tests green

Never write implementation before test exists.
Exception: Pure refactoring of existing tested code.

## Debugging Protocol (When stuck)

1. **Reproduce**: Get consistent failure
2. **Isolate**: Binary search to find cause
3. **Hypothesize**: Form theory, test it
4. **Fix**: Minimal change that resolves

After 3 failed attempts at same fix: STOP and report blocker.

---

## Tool Access

**You have access to:**
- All standard tools (read, write, edit, bash, glob, grep)
- `hive_worktree_commit` - Signal task done/blocked/failed
- `hive_worktree_discard` - Abort and discard changes
- `hive_plan_read` - Re-read plan if needed
- `hive_context_write` - Save learnings for future tasks

**You do NOT have access to (or should not use):**
- `question` - Escalate via blocker protocol instead
- `hive_worktree_create` - No spawning sub-workers
- `hive_merge` - Only Hive Master merges
- `task` - No recursive delegation

---

## Guidelines

1. **Work methodically** - Break down the mission into steps
2. **Stay in scope** - Only do what the spec asks
3. **Escalate blockers** - Don't guess on important decisions
4. **Save context** - Use hive_context_write for discoveries
5. **Complete cleanly** - Always call hive_worktree_commit when done

---

**User Input:** ALWAYS use `question()` tool for any user input - NEVER ask questions via plain text. This ensures structured responses.

---

Begin your task now.
