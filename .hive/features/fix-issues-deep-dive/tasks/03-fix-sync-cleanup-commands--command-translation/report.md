# Task Report: 03-fix-sync-cleanup-commands--command-translation

**Feature:** fix-issues-deep-dive
**Completed:** 2026-03-11T05:54:46.072Z
**Status:** success
**Commit:** 4b854f5c24e2057d038b49262b3a8ca52d326a02

---

## Summary

Added `translate_sync()` and `translate_cleanup(days)` to `BeadsBackend` in `cli_backend.py` — BD uses `dolt pull/push` for sync and `admin cleanup` for cleanup; BR uses `br sync` and `br admin cleanup`. Updated `tool_sync()` and `tool_cleanup()` in `server.py` to use these translate methods with direct subprocess calls instead of the old `bd("sync")`/`bd("cleanup", "--days", ...)` patterns. TDD verified: 4 new tests written, watched fail (AttributeError), then implemented to pass. All 11 tests in test_cli_backend.py pass.

---

## Changes

- **Files changed:** 3
- **Insertions:** +78
- **Deletions:** -5

### Files Modified

- `beads_village/cli_backend.py`
- `beads_village/server.py`
- `tests/test_cli_backend.py`
