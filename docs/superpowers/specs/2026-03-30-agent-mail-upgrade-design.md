> **Historical design (2026-03-30).** Since the security fixes, the workspace database is `~/.beads-village/.workspaces/<hash>/mail.db` (outside the repo), read and ack state is kept per agent, and `search_messages` only returns messages the caller may read. See `AGENTS.md` and `docs/THREAT-MODEL.md`.

# Agent Mail Upgrade — SQLite Messaging + Smart Reservations

## Summary

Upgrade beads-village's built-in messaging from file-per-message JSON to SQLite with FTS5 search, proper ack tracking, and smart reservations with shared/exclusive locks, region hints, and auto-notifications.

## Part 1: SQLite Messaging

### Storage

Single SQLite file at `{workspace}/.mail/mail.db` (WAL mode for concurrent reads).

Global messages at `~/.beads-village/{team}/mail.db`.

### Schema

```sql
CREATE TABLE messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sender      TEXT NOT NULL,
    subject     TEXT NOT NULL,
    body        TEXT DEFAULT '',
    thread_id   TEXT DEFAULT '',
    importance  TEXT DEFAULT 'normal',  -- normal|high|low
    ack_required INTEGER DEFAULT 0,
    workspace   TEXT DEFAULT '',
    is_global   INTEGER DEFAULT 0,
    created_at  REAL NOT NULL           -- time.time()
);

CREATE TABLE message_recipients (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  INTEGER NOT NULL REFERENCES messages(id),
    recipient   TEXT NOT NULL,           -- agent name or "all"
    read_at     REAL,                    -- timestamp when read
    ack_at      REAL                     -- timestamp when acknowledged
);

CREATE VIRTUAL TABLE fts_messages USING fts5(
    subject, body, content=messages, content_rowid=id
);

-- Triggers to keep FTS in sync
CREATE TRIGGER messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO fts_messages(rowid, subject, body) VALUES (new.id, new.subject, new.body);
END;
CREATE TRIGGER messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO fts_messages(fts_messages, rowid, subject, body) VALUES('delete', old.id, old.subject, old.body);
END;
```

### API Changes

**`send_msg()` — internal function**
- Same signature, writes to SQLite instead of JSON file
- Creates message row + recipient rows (one per `to`/`cc`, or single "all" row)
- Returns `{"sent": 1, "id": <message_id>, "global": bool}`

**`recv_msgs()` — internal function**
- Reads from SQLite with proper filtering (recipient, thread, unread)
- Marks messages as read (updates `read_at` on recipient rows)
- No more 50-file scan limit — uses SQL queries
- Returns messages with `read` and `acked` status per message

### New MCP Tools

**`search_messages(query, status?, limit?)`**
- FTS5 bm25 search across subject + body
- `status`: "all" (default), "unread", "acked", "unacked"
- `limit`: default 10
- Returns matching messages with relevance score

**`ack_message(id)`**
- Sets `ack_at` timestamp on recipient row for current agent
- Returns `{"acked": true, "message_id": id}`
- Auto-sends reply to sender: "Message acknowledged by {agent}"

### Migration

On first run, if `.mail/*.json` files exist and `mail.db` does not:
1. Create SQLite database
2. Import all JSON messages into `messages` + `message_recipients`
3. Rename `.mail/*.json` to `.mail/migrated/*.json` (keep as backup)
4. Log migration summary

### Cleanup

- `cleanup_messages(days=7)` now uses `DELETE FROM messages WHERE created_at < ?`
- FTS index auto-updated via triggers
- Called from `tool_cleanup()` instead of on every inbox read

## Part 2: Smart Reservations

### New Parameters for `reserve()`

```python
def tool_reserve(paths, reason=None, ttl=600, mode="exclusive", region=None):
    """
    mode: "exclusive" (default) — only this agent can access
          "shared"    — multiple agents can access if regions don't overlap
    region: optional string describing edit scope (e.g., "auth middleware lines 50-120")
    """
```

### Conflict Resolution Logic

```python
def check_conflict(path, requester, mode, region):
    existing = get_reservations_for_path(path)
    if not existing:
        return None  # No conflict

    for lock in existing:
        if lock.agent == requester:
            continue  # Same agent, allow

        if mode == "shared" and lock.mode == "shared":
            # Both shared — check region overlap
            if region and lock.region and not regions_overlap(region, lock.region):
                return None  # Different regions, allow shared access
            elif region and lock.region:
                return Conflict(lock, reason="overlapping regions")
            else:
                return None  # No region info, assume non-overlapping for shared

        # Any exclusive involved → conflict
        return Conflict(lock, reason="exclusive lock held")
```

**Region overlap detection**: Simple substring/keyword matching. If regions contain distinct identifiers (different function names, different line ranges, different module names), treat as non-overlapping. When ambiguous, default to "allow shared" (optimistic).

### Reservation JSON Format

Updated `.reservations/{hash}.json`:
```json
{
    "agent": "claude-code",
    "path": "src/app.py",
    "reason": "editing auth middleware",
    "mode": "exclusive",
    "region": "auth middleware lines 50-120",
    "ts": 1711756800.0,
    "ttl": 600
}
```

### Auto-Notifications

All notifications sent via SQLite messaging (thread_id = "reservations"):

**On successful reserve:**
```
→ broadcast: "🔒 {agent} reserved {path} ({mode}, region: {region})"
```

**On shared grant with existing holders:**
```
→ message to requester + existing holders:
  "🔒 Shared access: {agent} joined {path} (region: {region}).
   Other holders: {list}. Coordinate to avoid conflicts."
```

**On conflict (denied):**
```
→ message to requester:
  "⚠️ Cannot reserve {path}: held by {holder} ({mode}, region: {region}, TTL: {remaining}s).
   Suggestion: wait {remaining}s, or work on a different task (claim())."
```

**On release/done:**
```
→ broadcast: "🔓 {agent} released {path}"
```

**On TTL expiry** (checked during reserve/reservations calls):
```
→ broadcast: "⏰ {agent}'s lock on {path} expired (TTL exceeded)"
```

## Part 3: Files Changed

| File | Change |
|------|--------|
| `beads_village/messaging.py` | Rewrite: SQLite storage, FTS5, ack tracking, migration |
| `beads_village/tools/messaging.py` | Add `tool_search_messages()`, `tool_ack_message()` |
| `beads_village/tools/reservations.py` | Add `mode`, `region` params, conflict resolution, auto-notify |
| `beads_village/tools/__init__.py` | Register `search_messages`, `ack_message` in TOOLS dict |
| `beads_village/state.py` | Add `mail_db_path()` helper |
| `tests/test_messaging.py` | Rewrite for SQLite |
| `tests/test_reservations.py` | Add shared/exclusive/region/notify tests |
| `AGENTS.md` | Document new tools + reservation modes |
| `AGENTS-LITE.md` | Brief reference for new tools |

## Part 4: Tool Count Update

Current: 21 core + 6 br-only = 27 max
After: 23 core + 6 br-only = 29 max (+`search_messages`, +`ack_message`)

## Non-Goals

- No HTTP server (keep stdio MCP)
- No Git dual persistence (SQLite is sufficient for transient messages)
- No contact/consent model (agents in same workspace trust each other)
- No product bus / cross-repo grouping
- No attachment support
- No LLM summarization
- No workflow macros (beads-village has claim/done lifecycle already)
