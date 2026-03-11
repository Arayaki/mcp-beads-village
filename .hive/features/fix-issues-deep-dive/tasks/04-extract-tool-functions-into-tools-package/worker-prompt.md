# Hive Worker Assignment

You are a worker agent executing a task in an isolated git worktree.

## Assignment Details

| Field | Value |
|-------|-------|
| Feature | fix-issues-deep-dive |
| Task | 04-extract-tool-functions-into-tools-package |
| Task # | 4 |
| Branch | hive/fix-issues-deep-dive/04-extract-tool-functions-into-tools-package |
| Worktree | C:\Code\mcp-beads-village\.hive\.worktrees\fix-issues-deep-dive\04-extract-tool-functions-into-tools-package |

**CRITICAL**: All file operations MUST be within this worktree path:
`C:\Code\mcp-beads-village\.hive\.worktrees\fix-issues-deep-dive\04-extract-tool-functions-into-tools-package`

Do NOT modify files outside this directory.

---

## Your Mission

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
  task: "04-extract-tool-functions-into-tools-package",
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
  task: "04-extract-tool-functions-into-tools-package",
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
  task: "04-extract-tool-functions-into-tools-package",
  feature: "fix-issues-deep-dive",
  status: "failed",
  summary: "What went wrong and what was attempted"
})
```

If you made **partial progress** but can't continue:

```
hive_worktree_commit({
  task: "04-extract-tool-functions-into-tools-package",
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
