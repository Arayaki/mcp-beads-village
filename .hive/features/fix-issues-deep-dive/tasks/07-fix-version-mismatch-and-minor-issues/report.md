# Task Report: 07-fix-version-mismatch-and-minor-issues

**Feature:** fix-issues-deep-dive
**Completed:** 2026-03-11T06:18:50.804Z
**Status:** success
**Commit:** c86739058fed4c82e369a5dd739a76cc065bba34

---

## Summary

Fixed `_is_valid_bv()` in `bv_manager.py` by replacing hard-coded version string checks (`v0.`/`v1.`/`version`) with regex `re.match(r'bv\s+(v(ersion\s+)?)?\d+\.\d+', ...)` to accept any bv version (v2+). Updated both `pyproject.toml` and `package.json` versions from mismatched 1.3.0/1.3.3 to unified "1.4.0". Added 7 TDD tests in `TestIsValidBv` class (v0, v1, v2, long-form, wrong binary, nonzero exit, timeout) and fixed 2 pre-existing test failures by adding `_is_valid_bv` mocks. All 23 tests pass.

---

## Changes

- **Files changed:** 4
- **Insertions:** +291
- **Deletions:** -221

### Files Modified

- `beads_village/bv_manager.py`
- `package.json`
- `pyproject.toml`
- `tests/test_bv_manager.py`
