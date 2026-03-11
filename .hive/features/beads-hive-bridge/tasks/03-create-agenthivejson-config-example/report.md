# Task Report: 03-create-agenthivejson-config-example

**Feature:** beads-hive-bridge
**Completed:** 2026-03-11T08:19:06.479Z
**Status:** success
**Commit:** 0c1b2b0e9c79022668062fec2f37073d7494b132

---

## Summary

Created `docs/hive-bridge-setup.md` with 4 numbered setup steps: (1) add Beads Village to `.mcp.json`, (2) copy skill file to OpenCode skills directory (with Windows PowerShell variant), (3) configure `agent_hive.json` with `autoLoadSkills`/`skills` entries, (4) verify with `hive_skill("beads-bridge")`. Includes bridge tools reference, verification checklist, and troubleshooting for Windows NTFS lock issues (ENOENT, stale `.lock` files, handle persistence). All 3 JSON code blocks validated as parseable. Style matches existing `SETUP.md` and `WORKFLOW.md` docs.

---

## Changes

- **Files changed:** 1
- **Insertions:** +235
- **Deletions:** -0

### Files Modified

- `docs/hive-bridge-setup.md`
