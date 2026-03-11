# Task Report: 05-fix-toctou-race-condition-in-reservations

**Feature:** fix-issues-deep-dive
**Completed:** 2026-03-11T06:14:04.512Z
**Status:** success
**Commit:** 8e42e1743c57def28a83812369f26f6a77b0d1f8

---

## Summary

Fixed TOCTOU race in `try_atomic_reserve()` by replacing `os.path.exists()` check-then-write with `os.open(O_CREAT|O_EXCL|O_WRONLY)` for atomic new-file creation. Extracted `_write_reservation()` helper for the tempfile+replace pattern used when overwriting expired/same-agent reservations. Added `tests/test_reservations.py` with 4 TDD tests (new_succeeds, conflict_different_agent, expired_overwrite, same_agent_refresh) — all pass. Full suite: 34 passed, 2 pre-existing failures in test_bv_manager.py (unrelated).

---

## Changes

- **Files changed:** 2
- **Insertions:** +138
- **Deletions:** -18

### Files Modified

- `beads_village/tools/reservations.py`
- `tests/test_reservations.py`
