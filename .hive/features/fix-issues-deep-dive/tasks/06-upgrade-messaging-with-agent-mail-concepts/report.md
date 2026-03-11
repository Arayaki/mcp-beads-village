# Task Report: 06-upgrade-messaging-with-agent-mail-concepts

**Feature:** fix-issues-deep-dive
**Completed:** 2026-03-11T06:11:25.212Z
**Status:** success
**Commit:** 636a8ddc76c4df78fcc41b96498ab1bae18646a4

---

## Summary

Created `beads_village/messaging.py` with `MessageEnvelope` dataclass, `create_envelope()`, `envelope_to_dict()`, and `cleanup_messages(days, directory)`. Updated `beads_village/tools/messaging.py` to use the new module — `send_msg` now accepts `cc` and `ack_required`, `recv_msgs` accepts `thread` for filtering, both tool functions pass through the new params. Updated TOOLS registry in `tools/__init__.py` adding `cc`, `ack_required` to msg schema and `thread` to inbox schema. TDD verified: 9/9 tests pass in `tests/test_messaging.py` (basic, thread, cc×2, ack×2, inbox_filter, cleanup, envelope_fields). TOOLS count=21, backward compat confirmed.

---

## Changes

- **Files changed:** 4
- **Insertions:** +353
- **Deletions:** -36

### Files Modified

- `beads_village/messaging.py`
- `beads_village/tools/__init__.py`
- `beads_village/tools/messaging.py`
- `tests/test_messaging.py`
