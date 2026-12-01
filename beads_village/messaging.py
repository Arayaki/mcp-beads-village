"""SQLite-backed messaging with FTS5 search and per-agent read/ack receipts.

Replaces the old file-per-message JSON system. On first run, imports any
existing .mail/*.json files into mail.db, as UNVERIFIED legacy messages.

Trust rules (docs/THREAT-MODEL.md):
- `message_recipients` says who may see a message (an agent id or 'all');
  `receipts` says who has read / acked it. Read and ack state is always per
  agent, so one agent can never mark a broadcast read or acked for the others.
- Search and inbox only return messages the caller may read.
- Mail DB files are 0600 and are never opened through a symlink.
- Legacy JSON files are repo files: their sender field is never trusted.
"""

import logging
import math
import os
import re
import sqlite3
import stat
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from . import safety

log = logging.getLogger(__name__)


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

CREATE TABLE IF NOT EXISTS receipts (
    message_id  INTEGER NOT NULL REFERENCES messages(id),
    agent       TEXT NOT NULL,
    read_at     REAL,
    acked_at    REAL,
    PRIMARY KEY (message_id, agent)
);

CREATE INDEX IF NOT EXISTS idx_recipients_msg ON message_recipients(message_id);
CREATE INDEX IF NOT EXISTS idx_recipients_rcpt ON message_recipients(recipient);
CREATE INDEX IF NOT EXISTS idx_messages_thread ON messages(thread_id);
CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at);

CREATE TABLE IF NOT EXISTS mail_meta (
    key         TEXT PRIMARY KEY,
    value
);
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


SCHEMA_VERSION = 1  # PRAGMA user_version. 1 = receipts table is the source of read/ack state.
MAX_IMPORT = 200  # legacy JSON files imported per directory
MAX_IMPORT_BYTES = 64 * 1024
MAX_RECIPIENTS = 21  # to + 20 cc, same as the tool schema
_SIDECARS = ("-wal", "-shm", "-journal")
_IMPORTANCE = ("low", "normal", "high")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _private_db_files(db_path: str) -> None:
    """Create the DB file 0600 and tighten it and any existing -wal/-shm/-journal.

    open_private refuses a symlink, a FIFO or a file owned by someone else, so
    a hostile `.mail/mail.db` or `mail.db-wal` link in the repo is never
    followed. SQLite gives files it creates later the permissions of the main
    DB file, so they come out 0600 too.
    """
    os.close(safety.open_private(db_path, os.O_RDWR | os.O_CREAT, 0o600))
    for suffix in _SIDECARS:
        try:
            os.close(safety.open_private(db_path + suffix, os.O_RDWR, 0o600))
        except FileNotFoundError:
            pass


def _tighten_sidecars(db_path: str) -> None:
    """chmod the db and its -wal/-shm/-journal to 0600 BY PATH, never opening them.

    Used while a connection is open: closing ANY file descriptor on a database file drops the POSIX locks
    this process holds on it (SQLite warns about this), which let a second process recover the WAL under
    a live writer and fail with "locking protocol" when several agents opened one mailbox at once."""
    for suffix in ("",) + _SIDECARS:
        path = db_path + suffix
        try:
            st = os.lstat(path)
            if stat.S_ISREG(st.st_mode) and safety._ours(st) and st.st_mode & 0o077:
                os.chmod(path, st.st_mode & 0o600)
        except OSError:
            pass


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring an older database up to SCHEMA_VERSION. Old DBs keep working.

    v0 -> v1: read/ack state moves from `message_recipients` (one shared row
    per recipient, so a broadcast to 'all' had ONE read/ack state for every
    agent) to `receipts` (one row per agent). A direct message has a single
    named recipient, so its state is carried over. State on an 'all' row
    belonged to whichever agent touched it first and cannot be attributed, so
    it is dropped: the broadcast is unread and unacked for everyone again.
    A newer database (user_version above ours) is left alone.
    """
    if conn.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
        return
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:  # re-check under the lock
            conn.execute(
                """INSERT OR IGNORE INTO receipts (message_id, agent, read_at, acked_at)
                   SELECT message_id, recipient, MIN(read_at), MIN(ack_at)
                   FROM message_recipients
                   WHERE recipient != 'all' AND (read_at IS NOT NULL OR ack_at IS NOT NULL)
                     AND message_id IN (SELECT id FROM messages)
                   GROUP BY message_id, recipient"""
            )
            conn.execute(f"PRAGMA user_version = {int(SCHEMA_VERSION)}")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def _open_db(db_path: str) -> sqlite3.Connection:
    """Open (or create) a private mail database with WAL mode."""
    d = os.path.dirname(os.path.abspath(db_path))
    safety.private_dir(d, under=os.path.dirname(d))  # refuses a symlinked mailbox dir (e.g. a committed .mail link)
    _private_db_files(db_path)
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        if conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL")  # only settable before the first table; pruned space is given back
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA trusted_schema=OFF")  # a DB shipped in a repo must not run unsafe functions
        conn.executescript(_SCHEMA)
        try:
            conn.executescript(_FTS_SCHEMA)
            conn.executescript(_FTS_TRIGGERS)
        except sqlite3.OperationalError:
            # FTS5 not available — degrade gracefully (search will use LIKE)
            pass
        conn.row_factory = sqlite3.Row
        _migrate(conn)
        _tighten_sidecars(db_path)  # sidecars SQLite just created (by path: see there)
    except BaseException:
        conn.close()
        raise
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
    _prune_failed.clear()
    for conn in _conns.values():
        try:
            conn.close()
        except Exception:
            pass
    _conns.clear()


# ---------------------------------------------------------------------------
# Core send / receive
# ---------------------------------------------------------------------------

def _recipients(to: str, cc: Optional[List[str]]) -> List[str]:
    """Valid, de-duplicated recipient ids ('all' is allowed). Raises ArgError."""
    out: List[str] = []
    for r in [to] + list(cc or []):
        r = safety.validate_agent(r)
        if r not in out:
            out.append(r)
    if len(out) > MAX_RECIPIENTS:
        raise safety.ArgError("too many recipients")
    return out


def _me(agent) -> str:
    """The caller's own agent id. 'all' is the broadcast address, so nobody can BE it
    (it would read, ack and send as the whole team)."""
    if not isinstance(agent, str) or not agent or agent == "all" or len(agent) > 256:
        raise safety.ArgError("invalid agent id")
    return agent


def _insert_message(
    conn: sqlite3.Connection,
    sender: str,
    subject: str,
    body: str,
    recipients: List[str],
    thread_id: str = "",
    importance: str = "normal",
    ack_required: bool = False,
    workspace: str = "",
    is_global: bool = False,
    created_at: Optional[float] = None,
) -> int:
    """Insert a message and its recipient rows WITHOUT committing."""
    cur = conn.execute(
        """INSERT INTO messages
           (sender, subject, body, thread_id, importance, ack_required,
            workspace, is_global, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (sender, subject, body, thread_id, importance, int(ack_required),
         workspace, int(is_global), time.time() if created_at is None else created_at),
    )
    msg_id = cur.lastrowid
    for r in recipients:
        conn.execute(
            "INSERT INTO message_recipients (message_id, recipient) VALUES (?, ?)",
            (msg_id, r),
        )
    return msg_id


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
    """Insert a message and its recipient rows. Returns {id, sent, global}.

    `to` and every `cc` must be an agent id or 'all' (ArgError otherwise)."""
    recipients = _recipients(to, cc)
    _me(sender)
    conn = get_db(db_path)
    try:
        msg_id = _insert_message(conn, sender, subject, body, recipients, thread_id,
                                 importance, ack_required, workspace, is_global)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return {"sent": 1, "id": msg_id, "global": is_global}


# A message is addressed to an agent when one of its recipient rows names the
# agent or 'all'. EXISTS (not a join) so `to='all', cc=[me]` is one message.
_ADDRESSED = """EXISTS (SELECT 1 FROM message_recipients mr
                          WHERE mr.message_id = m.id AND mr.recipient IN (:agent, 'all'))"""


def addressed_to(db_path: str, message_id: int, agent: str) -> bool:
    """True when message `message_id` exists in this DB and is addressed to `agent`."""
    _me(agent)
    row = get_db(db_path).execute(
        f"SELECT 1 FROM messages m WHERE m.id = :id AND {_ADDRESSED}",
        {"id": message_id, "agent": agent},
    ).fetchone()
    return row is not None


def recv_messages(
    db_path: str,
    agent: str,
    n: int = 5,
    unread_only: bool = False,
    thread: str = "",
) -> List[dict]:
    """Fetch messages visible to *agent*. Marks them as read (for this agent only)."""
    _me(agent)
    conn = get_db(db_path)

    clauses = [_ADDRESSED]
    params: dict = {"agent": agent, "n": max(1, min(int(n), 1000))}

    if unread_only:
        clauses.append("r.read_at IS NULL")

    if thread:
        clauses.append("m.thread_id = :thread")
        params["thread"] = thread

    where = " AND ".join(clauses)

    rows = conn.execute(
        f"""SELECT m.id, m.sender, m.subject, m.body, m.thread_id,
                   m.importance, m.ack_required, m.workspace, m.is_global,
                   m.created_at, r.read_at, r.acked_at
            FROM messages m
            LEFT JOIN receipts r ON r.message_id = m.id AND r.agent = :agent
            WHERE {where}
            ORDER BY m.created_at DESC, m.id DESC
            LIMIT :n""",
        params,
    ).fetchall()

    # Mark unread rows as read, for this agent only
    now = time.time()
    try:
        for row in rows:
            if row["read_at"] is None:
                conn.execute(
                    """INSERT INTO receipts (message_id, agent, read_at) VALUES (?, ?, ?)
                       ON CONFLICT(message_id, agent) DO UPDATE SET read_at = COALESCE(read_at, excluded.read_at)""",
                    (row["id"], agent, now),
                )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    result = []
    for row in rows:
        result.append({
            "id": row["id"],
            "f": row["sender"],
            "s": row["subject"],
            "b": row["body"],
            "ts": _iso(row["created_at"]),
            "thread": row["thread_id"],
            "imp": row["importance"],
            "ack_required": bool(row["ack_required"]),
            "ws": row["workspace"],
            "global": bool(row["is_global"]),
            "read": True,  # it has just been read
            "acked": row["acked_at"] is not None,
        })

    result.reverse()  # oldest first
    return result


def _iso(ts) -> str:
    """created_at -> ISO text. A bad value (hand-edited DB) must not break the inbox."""
    try:
        return datetime.fromtimestamp(ts).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def _may_reply_to(sender, agent: str) -> bool:
    """An ack reply goes only to a real agent id, never to ourselves or to
    'all' (broadcast) or to a pseudo-sender such as `legacy:...`."""
    try:
        return safety.validate_agent(sender) not in ("all", agent)
    except safety.SafetyError:
        return False


def ack_message(db_path: str, message_id: int, agent: str) -> dict:
    """Acknowledge a message for `agent`. Returns {acked, message_id}.

    Only a recipient can ack (a DM to someone else, or an unknown id, is "not
    found"), and the ack counts for this agent only. If the message asked for
    an ack (ack_required) its sender gets one reply, written in the same
    transaction as the ack, so a failure leaves neither.
    """
    _me(agent)
    conn = get_db(db_path)
    now = time.time()
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        msg = conn.execute(
            f"""SELECT m.id, m.sender, m.subject, m.ack_required, m.is_global
                FROM messages m WHERE m.id = :id AND {_ADDRESSED}""",
            {"id": message_id, "agent": agent},
        ).fetchone()
        if msg is None:
            conn.rollback()
            return {"acked": False, "message_id": message_id, "reason": "not found"}

        cur = conn.execute(
            """INSERT INTO receipts (message_id, agent, read_at, acked_at) VALUES (?, ?, ?, ?)
               ON CONFLICT(message_id, agent) DO UPDATE
                 SET acked_at = excluded.acked_at, read_at = COALESCE(read_at, excluded.read_at)
                 WHERE acked_at IS NULL""",
            (message_id, agent, now, now),
        )
        if cur.rowcount == 0:
            conn.rollback()
            return {"acked": False, "message_id": message_id, "reason": "already acked"}

        if msg["ack_required"] and _may_reply_to(msg["sender"], agent):
            _insert_message(
                conn,
                sender=agent,
                subject=f"ACK: {msg['subject']}"[:500],
                body=f"Message {message_id} acknowledged by {agent}",
                recipients=[msg["sender"]],
                thread_id=f"ack-{message_id}",
                importance="low",
                is_global=bool(msg["is_global"]),
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise

    return {"acked": True, "message_id": message_id}


_SEARCH_COLS = """m.id, m.sender, m.subject, m.body, m.thread_id, m.importance,
                  m.created_at, m.workspace, m.is_global"""


def search_messages(
    db_path: str,
    query: str,
    status: str = "all",
    *,
    agent: str,
    limit: int = 10,
) -> List[dict]:
    """FTS5 search across subject + body. Falls back to LIKE if FTS unavailable.

    Only messages `agent` may read come back: addressed to the agent or to
    'all', or sent by the agent. `agent` is required (keyword): there is no
    "search everything" mode, and an empty agent returns nothing. Results are
    newest first: a relevance score (bm25) is computed over ALL messages, so
    returning it would leak how many hidden messages contain a term. `unread`
    and `acked` look at this agent's own receipt.
    """
    if not isinstance(agent, str) or not agent:
        return []
    _me(agent)
    conn = get_db(db_path)
    params: dict = {"agent": agent, "lim": max(1, min(int(limit), 1000)), "q": str(query)[:500]}

    if status == "unread":
        scope = (f"{_ADDRESSED} AND NOT EXISTS (SELECT 1 FROM receipts r WHERE r.message_id = m.id "
                 "AND r.agent = :agent AND r.read_at IS NOT NULL)")
    elif status == "acked":
        scope = (f"{_ADDRESSED} AND EXISTS (SELECT 1 FROM receipts r WHERE r.message_id = m.id "
                 "AND r.agent = :agent AND r.acked_at IS NOT NULL)")
    else:
        scope = f"(m.sender = :agent OR {_ADDRESSED})"

    try:
        rows = conn.execute(
            f"""SELECT {_SEARCH_COLS}
                FROM fts_messages
                JOIN messages m ON m.id = fts_messages.rowid
                WHERE fts_messages MATCH :q AND {scope}
                ORDER BY m.created_at DESC, m.id DESC
                LIMIT :lim""",
            params,
        ).fetchall()
    except sqlite3.OperationalError:
        # FTS5 missing or a query FTS cannot parse: fall back to a literal substring match
        params["like"] = "%" + re.sub(r"([\\%_])", r"\\\1", params["q"]) + "%"
        rows = conn.execute(
            f"""SELECT {_SEARCH_COLS}
                FROM messages m
                WHERE (m.subject LIKE :like ESCAPE '\\' OR m.body LIKE :like ESCAPE '\\') AND {scope}
                ORDER BY m.created_at DESC, m.id DESC
                LIMIT :lim""",
            params,
        ).fetchall()

    return [
        {
            "id": r["id"],
            "f": r["sender"],
            "s": r["subject"],
            "b": r["body"][:200],
            "thread": r["thread_id"],
            "imp": r["importance"],
            "ts": _iso(r["created_at"]),
            "ws": r["workspace"],
            "global": bool(r["is_global"]),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Retention: automatic and explicit pruning
# ---------------------------------------------------------------------------
#
# The rule (one place, `_PRUNABLE`). With retention R days, `cutoff = now - R days`, `hard = now - 4R days`:
#   a message is deleted when created_at < cutoff AND one of
#     - it does not ask for an ack (ack_required = 0);
#     - every recipient has acked it (each named recipient has a receipt with acked_at; a message
#       addressed to 'all' never counts as fully acked, because nobody knows who "everybody" is);
#     - it is older than `hard` (4 x retention): a dead agent cannot pin mail for ever.
#   Messages whose created_at is not a number (hand-edited database) or lies in the future are never deleted.
# Receipts and recipient rows of a deleted message go with it, in the same transaction (the FTS trigger
# drops the search entry). A clock that was set back deletes nothing (cutoff moves back with it); a clock
# that jumps far forward cannot be told from time passing, which is why the throttle below limits it to one pass an hour.

ACK_GRACE_FACTOR = 4  # an unacked ack_required message is kept up to this many times the retention
PRUNE_INTERVAL = 3600  # automatic pruning: at most once per hour per mail database
PRUNE_RETRY = 300  # after a failed automatic prune this process waits this long before it tries again
COMPACT_BUSY_MS = 100  # compaction (checkpoint, vacuum) gives up at once when another agent has the file
PRUNE_BUSY_MS = 2000  # a prune never waits longer than this for a lock another agent holds
MAX_RETENTION_DAYS = 3650
_META_KEY = "last_prune"
_prune_failed: dict = {}  # db path -> when the last automatic prune of this process failed

_PRUNABLE = """typeof(m.created_at) IN ('real', 'integer') AND m.created_at < :cutoff AND (
    COALESCE(m.ack_required, 0) = 0
    OR m.created_at < :hard
    OR NOT EXISTS (
        SELECT 1 FROM message_recipients mr
        WHERE mr.message_id = m.id
          AND (mr.recipient = 'all'
               OR NOT EXISTS (SELECT 1 FROM receipts r
                              WHERE r.message_id = m.id AND r.agent = mr.recipient AND r.acked_at IS NOT NULL))
    )
)"""


def _check_days(days) -> float:
    """`days` as a number in 0..3650; ValueError otherwise (a bad value must never mean "delete everything")."""
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not math.isfinite(days) \
            or not 0 <= days <= MAX_RETENTION_DAYS:
        raise ValueError(f"retention days must be a number from 0 to {MAX_RETENTION_DAYS}")
    return float(days)


def _pruned_recently(conn: sqlite3.Connection, now: float) -> bool:
    """True when some process pruned this database less than PRUNE_INTERVAL ago (either side of now, so a
    clock that moved cannot hold pruning off for long). An unreadable stamp counts as "never"."""
    row = conn.execute("SELECT value FROM mail_meta WHERE key = ?", (_META_KEY,)).fetchone()
    last = row[0] if row else None
    if isinstance(last, bool) or not isinstance(last, (int, float)) or not math.isfinite(last):
        return False
    return abs(now - last) < PRUNE_INTERVAL


def _compact(conn: sqlite3.Connection) -> None:
    """Give the pages of deleted mail back to the file system and keep the WAL small. Best effort.

    A database made before 2.1.0 has auto_vacuum off and cannot shrink, so it is rebuilt once with VACUUM
    (as context_store does); a new one only needs incremental_vacuum."""
    try:
        if conn.in_transaction:
            conn.commit()
        conn.execute(f"PRAGMA busy_timeout={COMPACT_BUSY_MS}")  # never wait for other agents' readers here
        try:
            conn.execute("INSERT INTO fts_messages(fts_messages) VALUES('optimize')")  # merge away the tombstones
            conn.commit()
        except sqlite3.OperationalError:
            conn.rollback()  # no FTS5 here
        if conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            conn.execute("VACUUM")
        else:
            conn.execute("PRAGMA incremental_vacuum").fetchall()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.Error as e:  # another agent holds the file: the next prune does it
        log.warning("mail compaction skipped: %s", e)
    finally:
        try:
            conn.execute("PRAGMA busy_timeout=5000")
        except sqlite3.Error:
            pass


def _prune(conn: sqlite3.Connection, retention_days: float, now: float, throttle: bool) -> int:
    """Delete prunable mail in ONE transaction; returns the number of messages deleted.

    With `throttle` the pass is skipped when another process pruned within the hour, and the stamp is
    written in the same transaction as the delete, so concurrent agents cannot both run it."""
    if throttle and _pruned_recently(conn, now):  # cheap read, no write lock
        return 0
    params = {"cutoff": now - retention_days * 86400, "hard": now - ACK_GRACE_FACTOR * retention_days * 86400}
    if conn.in_transaction:
        conn.commit()
    conn.execute(f"PRAGMA busy_timeout={PRUNE_BUSY_MS}")
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if throttle and _pruned_recently(conn, now):  # another process won the race
                conn.rollback()
                return 0
            # Decide once, then delete: removing the receipts first would change the answer for the messages after them.
            conn.execute("CREATE TEMP TABLE IF NOT EXISTS mail_doomed (id INTEGER PRIMARY KEY)")
            conn.execute("DELETE FROM mail_doomed")
            conn.execute(f"INSERT INTO mail_doomed SELECT m.id FROM messages m WHERE {_PRUNABLE}", params)
            conn.execute("DELETE FROM receipts WHERE message_id IN (SELECT id FROM mail_doomed)")
            conn.execute("DELETE FROM message_recipients WHERE message_id IN (SELECT id FROM mail_doomed)")
            deleted = conn.execute("DELETE FROM messages WHERE id IN (SELECT id FROM mail_doomed)").rowcount
            conn.execute("DELETE FROM mail_doomed")
            if throttle:
                conn.execute("INSERT OR REPLACE INTO mail_meta(key, value) VALUES (?, ?)", (_META_KEY, now))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.execute("PRAGMA busy_timeout=5000")
    if deleted > 0:
        _compact(conn)
    return deleted


def prune_messages(db_path: str, retention_days, *, now: Optional[float] = None) -> int:
    """Delete mail older than `retention_days` (0-3650) from one database, by the rule above.
    Not throttled: this is what the cleanup tool runs. Raises on a bad value or a database error."""
    days = _check_days(retention_days)
    return _prune(get_db(db_path), days, time.time() if now is None else float(now), throttle=False)


def auto_prune(db_path: str, retention_days=None, *, now: Optional[float] = None) -> int:
    """Throttled prune of one mailbox, called when a tool opens it. NEVER raises: a mailbox that cannot
    be pruned (locked, damaged, unsafe) is left alone and the tool call goes on.

    `retention_days` defaults to BEADS_MAIL_RETENTION_DAYS (0 = off). At most one pass per hour per
    database (the stamp is in the database); after a failure this process waits PRUNE_RETRY seconds.
    """
    try:
        if retention_days is None:
            from . import state

            retention_days = state.MAIL_RETENTION_DAYS
        if not retention_days:
            return 0
        days = _check_days(retention_days)
        now = time.time() if now is None else float(now)
        failed = _prune_failed.get(db_path)
        if failed is not None and 0 <= now - failed < PRUNE_RETRY:
            return 0
        try:
            return _prune(get_db(db_path), days, now, throttle=True)
        except BaseException:
            _prune_failed[db_path] = now
            raise
    except Exception as e:
        log.warning("mail prune skipped (%s)", type(e).__name__)
        return 0


def cleanup_messages(days: int = 7, directory: str = "", db_path: str = "") -> dict:
    """Delete old messages.

    If *db_path* is given, delete from SQLite by the retention rule (see `prune_messages`).
    If *directory* is given, delete old JSON files (legacy compat).
    """
    deleted = 0

    if db_path:
        return {"deleted": prune_messages(db_path, days)}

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
# Migration: legacy JSON files -> SQLite (UNVERIFIED)
# ---------------------------------------------------------------------------

def _legacy_sender(fname: str) -> str:
    """Pseudo-sender for an imported file: `legacy:<file stem>`. The ':' makes
    it impossible to be (or collide with) a real agent id."""
    stem = re.sub(r"[^A-Za-z0-9._-]", "_", fname[:-5] if fname.endswith(".json") else fname)
    return "legacy:" + stem[:40]


def _legacy_ts(fname: str, now: float) -> float:
    """Message time from the `<epoch>_<id>.json` file name; now if it is not a sane time."""
    try:
        ts = float(fname.split("_")[0])
    except ValueError:
        return now
    return ts if math.isfinite(ts) and 0 <= ts <= now else now


def _text(v, max_len: int, default: str = "") -> str:
    """str value without control characters, cut to max_len; anything else -> default."""
    if not isinstance(v, str):
        return default
    return _CONTROL.sub("", v)[:max_len]


def _legacy_message(fname: str, m: dict, now: float) -> Optional[tuple]:
    """(message fields, recipients) for one untrusted legacy file, or None to skip it."""
    subject = _text(m.get("s"), 500)
    to = m.get("t", "all")
    if not subject:
        return None
    try:
        recipients = _recipients(to, [c for c in m["cc"] if isinstance(c, str)][:20]
                                 if isinstance(m.get("cc"), list) else [])
    except safety.SafetyError:
        return None
    importance = m.get("imp") if m.get("imp") in _IMPORTANCE else "normal"
    return (
        dict(
            sender=_legacy_sender(fname),  # the file's own "f" is never used
            subject=subject,
            body=_text(m.get("b"), 50_000),
            thread_id=_text(m.get("thread"), 128),
            importance=importance,
            ack_required=m.get("ack_required") is True,
            workspace=_text(m.get("ws"), 1024),
            created_at=_legacy_ts(fname, now),
        ),
        recipients,
    )


def migrate_json_to_sqlite(json_dir: str, db_path: str) -> dict:
    """Import existing .mail/*.json messages into mail.db.

    The files live in the repo, so they are untrusted: each is read with
    `load_json_dict` (size cap, no symlinks), every field is validated, the
    sender becomes `legacy:<file>` (the "f" field is ignored: it could name any
    agent), and at most MAX_IMPORT files are read per run, newest first (the
    older rest count as skipped). Bad files are skipped and left in place. Imported files move to .mail/migrated/.
    Returns summary dict.
    """
    if not os.path.isdir(json_dir):
        return {"migrated": 0, "skipped": 0}
    # a symlinked .mail must not make us read and MOVE files elsewhere
    safety.private_dir(json_dir, under=os.path.dirname(os.path.abspath(json_dir)))

    names = []
    try:
        with os.scandir(json_dir) as it:
            for e in it:
                if e.name.endswith(".json") and not e.name.startswith("."):
                    names.append((e.name, e.is_file(follow_symlinks=False)))
    except OSError:
        return {"migrated": 0, "skipped": 0}
    if not names:
        return {"migrated": 0, "skipped": 0}
    names.sort(reverse=True)  # newest first: the cap drops the oldest files, not the newest

    conn = get_db(db_path)
    migrated = 0
    skipped = max(0, len(names) - MAX_IMPORT)
    now = time.time()
    migrated_dir = os.path.join(json_dir, "migrated")
    safety.private_dir(migrated_dir, under=json_dir)

    for fname, is_file in names[:MAX_IMPORT]:
        fp = os.path.join(json_dir, fname)
        m = safety.load_json_dict(fp, MAX_IMPORT_BYTES) if is_file else None
        parsed = _legacy_message(fname, m, now) if m is not None else None
        if parsed is None:
            skipped += 1
            continue
        fields, recipients = parsed
        try:
            _insert_message(conn, recipients=recipients, **fields)
            os.rename(fp, os.path.join(migrated_dir, fname))
            conn.commit()
        except OSError:
            conn.rollback()
            skipped += 1
            continue
        except BaseException:
            conn.rollback()
            raise
        migrated += 1

    return {"migrated": migrated, "skipped": skipped}
