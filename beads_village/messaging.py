"""SQLite-backed messaging with FTS5 search and per-recipient ack tracking.

Replaces the old file-per-message JSON system. On first run, migrates any
existing .mail/*.json files into mail.db automatically.
"""

import json
import os
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


# ---------------------------------------------------------------------------
# Legacy dataclass kept for backward compat (envelope_to_dict still used
# by parts of the codebase and tests).
# ---------------------------------------------------------------------------

@dataclass
class MessageEnvelope:
    sender: str
    to: str
    subject: str
    body: str = ""
    timestamp: str = ""
    thread_id: str = ""
    importance: str = "normal"
    cc: List[str] = field(default_factory=list)
    ack_required: bool = False
    issue: str = ""
    workspace: str = ""


def create_envelope(
    subject: str,
    sender: str,
    to: str,
    body: str = "",
    thread_id: str = "",
    importance: str = "normal",
    cc: Optional[List[str]] = None,
    ack_required: bool = False,
    issue: str = "",
    workspace: str = "",
) -> MessageEnvelope:
    return MessageEnvelope(
        sender=sender,
        to=to,
        subject=subject,
        body=body,
        timestamp=datetime.now().isoformat(),
        thread_id=thread_id,
        importance=importance,
        cc=cc or [],
        ack_required=ack_required,
        issue=issue,
        workspace=workspace,
    )


def envelope_to_dict(env: MessageEnvelope) -> dict:
    return {
        "f": env.sender,
        "t": env.to,
        "s": env.subject,
        "b": env.body,
        "ts": env.timestamp,
        "thread": env.thread_id,
        "imp": env.importance,
        "cc": env.cc,
        "ack_required": env.ack_required,
        "issue": env.issue,
        "ws": env.workspace,
    }


# ---------------------------------------------------------------------------
# SQLite helpers
# ---------------------------------------------------------------------------

_SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    sender      TEXT NOT NULL,
    subject     TEXT NOT NULL,
    body        TEXT DEFAULT '',
    thread_id   TEXT DEFAULT '',
    importance  TEXT DEFAULT 'normal',
    ack_required INTEGER DEFAULT 0,
    workspace   TEXT DEFAULT '',
    is_global   INTEGER DEFAULT 0,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS message_recipients (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    message_id  INTEGER NOT NULL REFERENCES messages(id),
    recipient   TEXT NOT NULL,
    read_at     REAL,
    ack_at      REAL
);

CREATE INDEX IF NOT EXISTS idx_recipients_msg ON message_recipients(message_id);
CREATE INDEX IF NOT EXISTS idx_recipients_rcpt ON message_recipients(recipient);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS fts_messages USING fts5(
    subject, body, content=messages, content_rowid=id
);
"""

_FTS_TRIGGERS = """
CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
    INSERT INTO fts_messages(rowid, subject, body) VALUES (new.id, new.subject, new.body);
END;

CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
    INSERT INTO fts_messages(fts_messages, rowid, subject, body) VALUES('delete', old.id, old.subject, old.body);
END;
"""


def _open_db(db_path: str) -> sqlite3.Connection:
    """Open (or create) a mail database with WAL mode."""
    conn = sqlite3.connect(db_path, timeout=5)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(_SCHEMA)
    try:
        conn.executescript(_FTS_SCHEMA)
        conn.executescript(_FTS_TRIGGERS)
    except sqlite3.OperationalError:
        # FTS5 not available — degrade gracefully (search will use LIKE)
        pass
    conn.row_factory = sqlite3.Row
    return conn


# Module-level connection cache (one per db path).
_conns: dict = {}


def get_db(db_path: str) -> sqlite3.Connection:
    """Return a cached connection for *db_path*, creating if needed."""
    conn = _conns.get(db_path)
    if conn is not None:
        try:
            conn.execute("SELECT 1")
            return conn
        except sqlite3.ProgrammingError:
            _conns.pop(db_path, None)
    conn = _open_db(db_path)
    _conns[db_path] = conn
    return conn


def close_all_dbs():
    """Close all cached connections (for tests / shutdown)."""
    for conn in _conns.values():
        try:
            conn.close()
        except Exception:
            pass
    _conns.clear()


# ---------------------------------------------------------------------------
# Core send / receive
# ---------------------------------------------------------------------------

def send_message(
    db_path: str,
    sender: str,
    subject: str,
    body: str = "",
    to: str = "all",
    cc: Optional[List[str]] = None,
    thread_id: str = "",
    importance: str = "normal",
    ack_required: bool = False,
    workspace: str = "",
    is_global: bool = False,
) -> dict:
    """Insert a message and its recipient rows. Returns {id, sent, global}."""
    conn = get_db(db_path)
    now = time.time()

    cur = conn.execute(
        """INSERT INTO messages
           (sender, subject, body, thread_id, importance, ack_required,
            workspace, is_global, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (sender, subject, body, thread_id, importance, int(ack_required),
         workspace, int(is_global), now),
    )
    msg_id = cur.lastrowid

    recipients = [to] + (cc or [])
    for r in recipients:
        conn.execute(
            "INSERT INTO message_recipients (message_id, recipient) VALUES (?, ?)",
            (msg_id, r),
        )

    conn.commit()
    return {"sent": 1, "id": msg_id, "global": is_global}


def recv_messages(
    db_path: str,
    agent: str,
    n: int = 5,
    unread_only: bool = False,
    thread: str = "",
) -> List[dict]:
    """Fetch messages visible to *agent*. Marks them as read."""
    conn = get_db(db_path)

    clauses = ["(mr.recipient = ? OR mr.recipient = 'all')"]
    params: list = [agent]

    if unread_only:
        clauses.append("mr.read_at IS NULL")

    if thread:
        clauses.append("m.thread_id = ?")
        params.append(thread)

    where = " AND ".join(clauses)

    rows = conn.execute(
        f"""SELECT m.id, m.sender, m.subject, m.body, m.thread_id,
                   m.importance, m.ack_required, m.workspace, m.is_global,
                   m.created_at, mr.read_at, mr.ack_at, mr.id AS mr_id
            FROM messages m
            JOIN message_recipients mr ON mr.message_id = m.id
            WHERE {where}
            ORDER BY m.created_at DESC
            LIMIT ?""",
        (*params, n),
    ).fetchall()

    # Mark unread rows as read
    now = time.time()
    for row in rows:
        if row["read_at"] is None:
            conn.execute(
                "UPDATE message_recipients SET read_at = ? WHERE id = ?",
                (now, row["mr_id"]),
            )
    conn.commit()

    result = []
    for row in rows:
        result.append({
            "id": row["id"],
            "f": row["sender"],
            "s": row["subject"],
            "b": row["body"],
            "ts": datetime.fromtimestamp(row["created_at"]).isoformat(),
            "thread": row["thread_id"],
            "imp": row["importance"],
            "ack_required": bool(row["ack_required"]),
            "ws": row["workspace"],
            "global": bool(row["is_global"]),
            "read": row["read_at"] is not None or True,
            "acked": row["ack_at"] is not None,
        })

    result.reverse()  # oldest first
    return result


def ack_message(db_path: str, message_id: int, agent: str) -> dict:
    """Acknowledge a message. Returns {acked, message_id}."""
    conn = get_db(db_path)
    now = time.time()

    cur = conn.execute(
        """UPDATE message_recipients SET ack_at = ?
           WHERE message_id = ? AND (recipient = ? OR recipient = 'all')
           AND ack_at IS NULL""",
        (now, message_id, agent),
    )
    conn.commit()

    if cur.rowcount == 0:
        return {"acked": False, "message_id": message_id, "reason": "not found or already acked"}

    # Auto-reply to sender
    sender_row = conn.execute(
        "SELECT sender, subject FROM messages WHERE id = ?", (message_id,)
    ).fetchone()
    if sender_row:
        send_message(
            db_path=db_path,
            sender=agent,
            subject=f"ACK: {sender_row['subject']}",
            body=f"Message {message_id} acknowledged by {agent}",
            to=sender_row["sender"],
            thread_id=f"ack-{message_id}",
            importance="low",
        )

    return {"acked": True, "message_id": message_id}


def search_messages(
    db_path: str,
    query: str,
    status: str = "all",
    agent: str = "",
    limit: int = 10,
) -> List[dict]:
    """FTS5 search across subject + body. Falls back to LIKE if FTS unavailable."""
    conn = get_db(db_path)

    # Try FTS5 first
    try:
        if status == "unread" and agent:
            rows = conn.execute(
                """SELECT m.id, m.sender, m.subject, m.body, m.thread_id,
                          m.importance, m.created_at, m.workspace, m.is_global,
                          bm25(fts_messages) AS rank
                   FROM fts_messages
                   JOIN messages m ON m.id = fts_messages.rowid
                   JOIN message_recipients mr ON mr.message_id = m.id
                   WHERE fts_messages MATCH ?
                     AND (mr.recipient = ? OR mr.recipient = 'all')
                     AND mr.read_at IS NULL
                   ORDER BY rank
                   LIMIT ?""",
                (query, agent, limit),
            ).fetchall()
        elif status == "acked" and agent:
            rows = conn.execute(
                """SELECT m.id, m.sender, m.subject, m.body, m.thread_id,
                          m.importance, m.created_at, m.workspace, m.is_global,
                          bm25(fts_messages) AS rank
                   FROM fts_messages
                   JOIN messages m ON m.id = fts_messages.rowid
                   JOIN message_recipients mr ON mr.message_id = m.id
                   WHERE fts_messages MATCH ?
                     AND (mr.recipient = ? OR mr.recipient = 'all')
                     AND mr.ack_at IS NOT NULL
                   ORDER BY rank
                   LIMIT ?""",
                (query, agent, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT m.id, m.sender, m.subject, m.body, m.thread_id,
                          m.importance, m.created_at, m.workspace, m.is_global,
                          bm25(fts_messages) AS rank
                   FROM fts_messages
                   JOIN messages m ON m.id = fts_messages.rowid
                   WHERE fts_messages MATCH ?
                   ORDER BY rank
                   LIMIT ?""",
                (query, limit),
            ).fetchall()
    except sqlite3.OperationalError:
        # FTS5 not available — fallback to LIKE
        like_q = f"%{query}%"
        rows = conn.execute(
            """SELECT m.id, m.sender, m.subject, m.body, m.thread_id,
                      m.importance, m.created_at, m.workspace, m.is_global,
                      0 AS rank
               FROM messages m
               WHERE m.subject LIKE ? OR m.body LIKE ?
               ORDER BY m.created_at DESC
               LIMIT ?""",
            (like_q, like_q, limit),
        ).fetchall()

    return [
        {
            "id": r["id"],
            "f": r["sender"],
            "s": r["subject"],
            "b": r["body"][:200],
            "thread": r["thread_id"],
            "imp": r["importance"],
            "ts": datetime.fromtimestamp(r["created_at"]).isoformat(),
            "ws": r["workspace"],
            "global": bool(r["is_global"]),
            "rank": r["rank"],
        }
        for r in rows
    ]


def cleanup_messages(days: int = 7, directory: str = "", db_path: str = "") -> dict:
    """Delete old messages.

    If *db_path* is given, delete from SQLite.
    If *directory* is given, delete old JSON files (legacy compat).
    """
    deleted = 0

    if db_path:
        conn = get_db(db_path)
        cutoff = time.time() - (days * 86400)
        # Delete recipient rows first (FK)
        conn.execute(
            "DELETE FROM message_recipients WHERE message_id IN "
            "(SELECT id FROM messages WHERE created_at < ?)",
            (cutoff,),
        )
        cur = conn.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
        deleted = cur.rowcount
        conn.commit()
        return {"deleted": deleted}

    # Legacy JSON cleanup
    if directory:
        cutoff = time.time() - (days * 86400)
        try:
            for fname in os.listdir(directory):
                if not fname.endswith(".json") or fname.startswith("."):
                    continue
                ts_part = fname.split("_")[0]
                try:
                    file_ts = float(ts_part)
                except ValueError:
                    continue
                if file_ts < cutoff:
                    try:
                        os.remove(os.path.join(directory, fname))
                        deleted += 1
                    except OSError:
                        pass
        except OSError:
            pass

    return {"deleted": deleted}


# ---------------------------------------------------------------------------
# Migration: JSON files → SQLite
# ---------------------------------------------------------------------------

def migrate_json_to_sqlite(json_dir: str, db_path: str) -> dict:
    """Import existing .mail/*.json messages into mail.db.

    Moves migrated files to .mail/migrated/ as backup.
    Returns summary dict.
    """
    if not os.path.isdir(json_dir):
        return {"migrated": 0, "skipped": 0}

    json_files = [f for f in os.listdir(json_dir)
                  if f.endswith(".json") and not f.startswith(".")]
    if not json_files:
        return {"migrated": 0, "skipped": 0}

    conn = get_db(db_path)
    migrated = 0
    skipped = 0
    migrated_dir = os.path.join(json_dir, "migrated")
    os.makedirs(migrated_dir, exist_ok=True)

    for fname in json_files:
        fp = os.path.join(json_dir, fname)
        try:
            with open(fp, encoding="utf-8") as f:
                m = json.load(f)

            # Parse timestamp from filename
            ts_part = fname.split("_")[0]
            try:
                created_at = float(ts_part)
            except ValueError:
                created_at = time.time()

            sender = m.get("f", "unknown")
            subject = m.get("s", "")
            body = m.get("b", "")
            thread_id = m.get("thread", "")
            importance = m.get("imp", "normal")
            ack_required = 1 if m.get("ack_required") else 0
            workspace = m.get("ws", "")
            is_global = 0
            to = m.get("t", "all")

            cur = conn.execute(
                """INSERT INTO messages
                   (sender, subject, body, thread_id, importance, ack_required,
                    workspace, is_global, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (sender, subject, body, thread_id, importance, ack_required,
                 workspace, is_global, created_at),
            )
            msg_id = cur.lastrowid

            # Add recipient
            conn.execute(
                "INSERT INTO message_recipients (message_id, recipient) VALUES (?, ?)",
                (msg_id, to),
            )

            # Add CC recipients
            for cc_r in m.get("cc", []):
                conn.execute(
                    "INSERT INTO message_recipients (message_id, recipient) VALUES (?, ?)",
                    (msg_id, cc_r),
                )

            # Move to migrated/
            os.rename(fp, os.path.join(migrated_dir, fname))
            migrated += 1

        except (json.JSONDecodeError, OSError, KeyError) as exc:
            skipped += 1

    conn.commit()
    return {"migrated": migrated, "skipped": skipped}
