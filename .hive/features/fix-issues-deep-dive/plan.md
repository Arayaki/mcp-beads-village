# Fix Issues Deep-Dive: Major Upgrade (v3 — post-review-2)

## Discovery

### Original Request
- "Fix các vấn đề đã phát hiện" — all issues from full deep-dive analysis
- Support both beads Go (bd) and beads Rust (br)
- Upgrade built-in agent mail to match MCP Agent Mail concepts
- Full refactor + TDD + comprehensive tests

### Interview Summary
- **Backend**: Dual-backend (bd Go v0.59+ Dolt AND br Rust SQLite+JSONL)
- **Daemon**: Remove (dead code since bd v0.59)
- **Agent Mail**: Upgrade messaging with threads, cc, ack_required, message cleanup
- **Testing**: TDD (Red → Green → Refactor)
- **Scope**: Full — fix + refactor + tests

### Research Findings
- `beads Go v0.59`: daemon removed, SQLite removed, Dolt-only, `bd sync` deprecated, `cleanup` → `bd admin cleanup`, `stats` removed
- `beads Rust (br)`: SQLite+JSONL, no daemon, explicit sync (`br sync`), binary `br`
- `MCP Agent Mail`: threads (thread_id), to/cc/bcc, ack_required, GFM body, advisory leases
- Current `bd_daemon_client.py`: 427 lines of dead code
- Current server.py: 2118 lines, 0 tests, global mutable state
- TOCTOU race in reservation via check-then-replace pattern
- Version mismatch: npm=1.3.3 vs pyproject=1.3.0

### Dual-Backend Compatibility Contract
**Detection heuristic** (in order):
1. Check env var `BEADS_BACKEND` — if set to `bd` or `br`, use that
2. Check `bd --version` — if returncode 0 AND output contains "bd", use BD
3. Check `br --version` — if returncode 0 AND output contains "br", use BR
4. If BOTH exist: prefer `bd` (Go is upstream reference implementation)
5. If NEITHER exists: raise clear error with install instructions for both

**Command translation matrix**:
| Operation | bd (Go v0.59+) | br (Rust) |
|---|---|---|
| init | `bd init` | `br init` |
| create | `bd create TITLE -t TYPE -p PRI --labels L --json` | `br create TITLE -t TYPE -p PRI --labels L --json` |
| list | `bd list --status S --limit N --json` | `br list --status S --limit N --json` |
| show | `bd show ID --json` | `br show ID --json` |
| update | `bd update ID --status S --add-label L` | `br update ID --status S --add-label L` |
| close | `bd close ID --reason R --json` | `br close ID --reason R --json` |
| ready | `bd ready --limit N --json` | `br ready --limit N --json` |
| sync | `bd dolt push` + `bd dolt pull` | `br sync` |
| cleanup | `bd admin cleanup --older-than Nd` | `br admin cleanup --older-than Nd` |
| doctor | `bd doctor --fix --json` | `br doctor --fix --json` |
| dep add | `bd dep add FROM TO --type T` | `br dep add FROM TO --type T` |

**Unsupported feature behavior**:
- If a command is unsupported on the detected backend → return `{"error": "...", "hint": "This feature requires {backend_name}. Install: {url}"}`
- Never silently no-op

---

## Non-Goals (What we're NOT building)
- Full MCP Agent Mail archive format (Git inbox/outbox projections)
- Dolt server management UI/tools
- Attachment support in messaging
- Advisory lease mode for reservations (keep hard locks)
- Breaking changes to existing MCP tool signatures
- Auto-download of bd/br binaries (user installs manually)

---

## Tasks

### 1. Extract state, config, and helpers into separate modules

**Depends on**: none

**Files:**
- Create: `beads_village/state.py`
- Create: `beads_village/helpers.py`
- Modify: `beads_village/server.py:1-100,269-415` — move code out
- Test: `tests/test_helpers.py`

**What to do**:
- Step 1: Write failing tests for helper functions
  ```python
  # tests/test_helpers.py
  import pytest
  from beads_village.helpers import j, path_hash, normalize_path, to_posix_path

  def test_j_compact_json():
      assert j({"a": 1}) == '{"a":1}'

  def test_path_hash_deterministic():
      assert path_hash("src/foo.py") == path_hash("src/foo.py")
      assert len(path_hash("src/foo.py")) == 12

  def test_normalize_path_relative():
      result = normalize_path("src/foo.py")
      assert "/" in result  # POSIX format

  def test_normalize_path_traversal_blocked():
      with pytest.raises(ValueError, match="outside workspace"):
          normalize_path("../../etc/passwd")

  def test_to_posix_path():
      assert to_posix_path("src\\foo\\bar.py") == "src/foo/bar.py"
  ```
- Step 2: Run → verify FAIL: `python -m pytest tests/test_helpers.py -v`
  - Expected: `ModuleNotFoundError: No module named 'beads_village.helpers'`
- Step 3: Create `beads_village/helpers.py` — extract from server.py:
  - `j()` (line ~313)
  - `path_hash()` (~317)
  - `to_posix_path()` (~321)
  - `normalize_path()` (~329)
  - `ensure_dir()` (~269)
- Step 4: Create `beads_village/state.py` — extract from server.py:
  - `State` dataclass (~70-86), `S = State()` global
  - `AGENT`, `WS`, `TEAM` globals (~60-68), `BEADS_VILLAGE_BASE` (~46-50)
  - Directory getters: `_get_team_mail_dir`, `_get_team_registry_dir`, `get_available_teams`, `global_mail_dir`, `agent_registry_dir`, `mail_dir`, `reservation_dir`
- Step 5: Update `server.py` to import from new modules
- Step 6: Run tests → verify PASS: `python -m pytest tests/test_helpers.py -v`
- Step 7: Verify server still works: `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → `21`
- Step 8: Commit

**Must NOT do**: Change any function behavior. Move tool functions yet.

**Verify**:
- [ ] `python -m pytest tests/test_helpers.py -v` → 5 tests PASS
- [ ] `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → 21

---

### 2. Remove daemon client and create CLI backend abstraction

**Depends on**: 1

**Files:**
- Delete: `beads_village/bd_daemon_client.py`
- Create: `beads_village/cli_backend.py`
- Modify: `beads_village/server.py` — replace daemon imports and `bd()` function
- Test: `tests/test_cli_backend.py`

**What to do**:
- Step 1: Write 7 failing tests (enum, detect_bd, detect_br_fallback, detect_none_raises, detect_env_override, run_json, run_error)
- Step 2: Run → FAIL
- Step 3: Create `beads_village/cli_backend.py` with `BackendType` enum, `detect_backend()`, `BeadsBackend` class
- Step 4: Delete `beads_village/bd_daemon_client.py`
- Step 5: Update `server.py` — remove daemon code, replace `bd()` with backend wrapper
- Step 6: Run tests → PASS
- Step 7: Commit

**Must NOT do**: Change MCP tool signatures.

**Verify**:
- [ ] `python -m pytest tests/test_cli_backend.py -v` → 7 tests PASS
- [ ] `bd_daemon_client.py` deleted
- [ ] `python -c "from beads_village.server import TOOLS; print(len(TOOLS))"` → 21
- [ ] `tilth "bd_daemon_client" --scope beads_village` → 0 matches

---

### 3. Fix sync, cleanup commands + command translation

**Depends on**: 2

**Files:**
- Modify: `beads_village/cli_backend.py`
- Modify: `beads_village/server.py` — update tool_sync, tool_cleanup
- Test: `tests/test_cli_backend.py`

**What to do**:
- Step 1: Write 3 failing tests
  ```python
  def test_translate_sync_bd():
      b = BeadsBackend(BackendType.BD, "/tmp")
      cmds = b.translate_sync()
      assert cmds == [["bd", "dolt", "pull"], ["bd", "dolt", "push"]]

  def test_translate_sync_br():
      b = BeadsBackend(BackendType.BR, "/tmp")
      cmds = b.translate_sync()
      assert cmds == [["br", "sync"]]

  def test_translate_cleanup_bd():
      b = BeadsBackend(BackendType.BD, "/tmp")
      cmd = b.translate_cleanup(days=2)
      assert cmd == ["bd", "admin", "cleanup", "--older-than", "2d", "--json"]

  def test_translate_cleanup_br():
      b = BeadsBackend(BackendType.BR, "/tmp")
      cmd = b.translate_cleanup(days=3)
      assert cmd == ["br", "admin", "cleanup", "--older-than", "3d", "--json"]
  ```
- Step 2: Run → verify FAIL (methods may not exist yet or return wrong values)
- Step 3: Implement/update `translate_sync()` and `translate_cleanup()` in cli_backend.py
- Step 4: Update `tool_sync()` to use `_get_backend().translate_sync()` — run each command via subprocess
- Step 5: Update `tool_cleanup()` to use `_get_backend().translate_cleanup(days)` — run via subprocess
- Step 6: Run all tests → PASS: `python -m pytest tests/test_cli_backend.py -v`
- Step 7: Commit

**Must NOT do**: Expose Dolt-specific tools as separate MCP tools.

**Verify**:
- [ ] `python -m pytest tests/test_cli_backend.py -v` → all PASS (now ~11 tests)
- [ ] No call to bare `bd sync` remains in codebase: `tilth "bd.*sync" --scope beads_village` → only new translate calls

---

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

### 5. Fix TOCTOU race condition in reservations

**Depends on**: 4

**Files:**
- Modify: `beads_village/tools/reservations.py`
- Test: `tests/test_reservations.py`

**What to do**:
- Step 1: Write 4 failing tests (new_succeeds, conflict_different_agent, expired_overwrite, same_agent_refresh)
- Step 2: Run → verify tests run against current code
- Step 3: Fix `try_atomic_reserve()` — use `O_CREAT|O_EXCL` for new file creation
- Step 4: Run tests → PASS
- Step 5: Commit

**Must NOT do**: Change reservation API. Implement advisory leases.

**Verify**:
- [ ] `python -m pytest tests/test_reservations.py -v` → 4 tests PASS
- [ ] `tilth "O_CREAT" --scope beads_village/tools/reservations.py` → match found

---

### 6. Upgrade messaging with Agent Mail concepts

**Depends on**: 4

**Files:**
- Create: `beads_village/messaging.py`
- Modify: `beads_village/tools/messaging.py`
- Modify: `beads_village/server.py` — add new params to TOOLS registry
- Test: `tests/test_messaging.py`

**Scope constraints** (exactly these, no more):
- `thread_id`: string, defaults to current issue ID
- `cc`: list of agent IDs
- `ack_required`: bool, default False
- `cleanup_messages(days)`: delete old .mail/*.json
- `inbox(thread=...)`: filter by thread_id
- NO: bcc, attachments, advisory leases, inbox/outbox projections, agent registration

**What to do**:
- Step 1: Write 7 failing tests (basic, thread, cc, ack, inbox_filter, cleanup, envelope_fields)
- Step 2: Create `beads_village/messaging.py` with MessageEnvelope dataclass + functions
- Step 3: Update tools/messaging.py to use new module
- Step 4: Update TOOLS registry — add cc, thread, ack_required params to msg tool schema
- Step 5: Run tests → PASS
- Step 6: Commit

**Must NOT do**: Break existing msg(subj="test"). Add bcc/attachments. Change .mail/ structure.

**Verify**:
- [ ] `python -m pytest tests/test_messaging.py -v` → 7 tests PASS
- [ ] Backward compat: `msg(subj="test")` works
- [ ] New params: `msg(subj="test", cc=["a2"], thread="bd-42", ack_required=True)` works

---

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
