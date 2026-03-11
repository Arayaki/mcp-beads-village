# Hive Worker Assignment

You are a worker agent executing a task in an isolated git worktree.

## Assignment Details

| Field | Value |
|-------|-------|
| Feature | fix-issues-deep-dive |
| Task | 09-update-documentation |
| Task # | 9 |
| Branch | hive/fix-issues-deep-dive/09-update-documentation |
| Worktree | C:\Code\mcp-beads-village\.hive\.worktrees\fix-issues-deep-dive\09-update-documentation |

**CRITICAL**: All file operations MUST be within this worktree path:
`C:\Code\mcp-beads-village\.hive\.worktrees\fix-issues-deep-dive\09-update-documentation`

Do NOT modify files outside this directory.

---

## Your Mission

# Task: 09-update-documentation

## Feature: fix-issues-deep-dive

## Dependencies

- **1. extract-state-config-and-helpers-into-separate-modules** (01-extract-state-config-and-helpers-into-separate-modules)
- **2. remove-daemon-client-and-create-cli-backend-abstraction** (02-remove-daemon-client-and-create-cli-backend-abstraction)
- **3. fix-sync-cleanup-commands--command-translation** (03-fix-sync-cleanup-commands--command-translation)
- **4. extract-tool-functions-into-tools-package** (04-extract-tool-functions-into-tools-package)
- **5. fix-toctou-race-condition-in-reservations** (05-fix-toctou-race-condition-in-reservations)
- **6. upgrade-messaging-with-agent-mail-concepts** (06-upgrade-messaging-with-agent-mail-concepts)
- **7. fix-version-mismatch-and-minor-issues** (07-fix-version-mismatch-and-minor-issues)
- **8. add-comprehensive-server-and-integration-tests** (08-add-comprehensive-server-and-integration-tests)

## Plan Section

### 9. Update documentation

**Depends on**: 1, 2, 3, 4, 5, 6, 7, 8

**Files:**
- Modify: `AGENTS.md` — sections: Quick Start, Tool Reference, Error Handling
- Modify: `AGENTS-LITE.md` — update tool list
- Modify: `README.md` — sections: Quick Start, Architecture, Changelog
- Modify: `docs/SETUP.md` — add br installation

**What to do**:
- Step 1: Update `AGENTS.md`:
  - Remove all mentions of "daemon" (search & replace)
  - Add to Quick Start: "Supports both `bd` (Go) and `br` (Rust) backends"
  - Add `cc`, `thread`, `ack_required` params to `msg` tool reference
  - Update `sync` description: "Syncs with git (bd: dolt push/pull, br: br sync)"
- Step 2: Update `AGENTS-LITE.md`:
  - Add note: "Works with bd (Go) or br (Rust)"
  - Add msg new params
- Step 3: Update `README.md`:
  - Add "Beads Rust" to Quick Start install section
  - Update Architecture diagram to show dual-backend
  - Add v1.4.0 changelog entry
- Step 4: Update `docs/SETUP.md`:
  - Add `cargo install --git https://github.com/Dicklesworthstone/beads_rust` as alternative
- Step 5: Commit

**Verify**:
- [ ] `tilth "daemon" --scope AGENTS.md` → 0 matches (all removed)
- [ ] `tilth "br" --scope README.md` → matches found (br mentioned)
- [ ] `tilth "1.4.0" --scope README.md` → match found (changelog)
- [ ] `tilth "beads_rust" --scope docs/SETUP.md` → match found (install instruction)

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
- 07-fix-version-mismatch-and-minor-issues: Fixed `_is_valid_bv()` in `bv_manager.py` by replacing hard-coded version string checks (`v0.`/`v1.`/`version`) with regex `re.match(r'bv\s+(v(ersion\s+)?)?\d+\.\d+', ...)` to accept any bv version (v2+). Updated both `pyproject.toml` and `package.json` versions from mismatched 1.3.0/1.3.3 to unified "1.4.0". Added 7 TDD tests in `TestIsValidBv` class (v0, v1, v2, long-form, wrong binary, nonzero exit, timeout) and fixed 2 pre-existing test failures by adding `_is_valid_bv` mocks. All 23 tests pass.
- 08-add-comprehensive-server-and-integration-tests: Created 4 test files: `tests/test_server_protocol.py` (4 tests: initialize, tools_list_count, unknown_tool_error, ping), `tests/test_tools_lifecycle.py` (3 tests: init_creates_directories, claim_no_tasks, done_clears_state), `tests/test_tools_issues.py` (3 tests: add_requires_title, add_validates_priority, ls_returns_paginated), `tests/test_state.py` (2 tests: state_defaults, reserved_files_is_set). All 12 new tests pass, all 52 pre-existing tests unaffected. Full suite: 64 passed, 0 failures. All backend calls mocked — no real bd/br binary required.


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
  task: "09-update-documentation",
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
  task: "09-update-documentation",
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
  task: "09-update-documentation",
  feature: "fix-issues-deep-dive",
  status: "failed",
  summary: "What went wrong and what was attempted"
})
```

If you made **partial progress** but can't continue:

```
hive_worktree_commit({
  task: "09-update-documentation",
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
