"""Keep big tool output out of the agent's context (ideas from context-mode).

- Run, then replace: a tool result over OUTPUT_CAP is chunked and indexed in
  SQLite FTS5; the agent gets only the best-matching chunks plus a ref.
- find(query, ref?) searches stored output later (BM25), whole chunks only.
- A small journal (tool, bytes, errors) feeds stats and the resume() block.

Everything lives in `state.ws_data_dir()/context.db` (WAL mode), outside the
repo: `~/.beads-village/.workspaces/<hash of the workspace>/`. A repo cannot
ship a database that the server then opens.

The file is private (dir 0700, file 0600) and is ours or nothing: a symlinked
data dir, a symlinked or hard-linked db or sidecar, a db owned by someone else
or one whose schema is not exactly ours is refused. Rows belong to the agent
that stored them; search and get_chunk only return the caller's own.

The db cannot grow without bound: one output is indexed up to MAX_STORE_BYTES,
all outputs together up to MAX_TOTAL_BYTES (oldest evicted on store), the
journal keeps MAX_JOURNAL_ROWS rows, and rows older than KEEP_SECONDS are
dropped when the file is opened and every PRUNE_EVERY stores. prune() also
gives the space back to the file system.

Disk use is larger than the text cap: the FTS index and its row overhead add
about 1.2x the text again. So the file itself is capped too: when the live
pages exceed MAX_DB_BYTES the oldest outputs go until the text is small enough
to fit (the ratio live/text decides how much), and the WAL file is kept to
MAX_WAL_BYTES (`journal_size_limit`, plus a TRUNCATE checkpoint when it grew
past that). Worst case on disk: about MAX_DB_BYTES + 2 x MAX_WAL_BYTES (WAL, and free pages not yet vacuumed).
"""

import json
import logging
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional

from . import state as _state
from .safety import UnsafePath, open_private

log = logging.getLogger("beads_village")

OUTPUT_CAP = 4096  # bytes; larger results are stored and replaced
RETURN_BUDGET = 1200  # bytes of matching chunks shown instead
CHUNK_MAX = 1024  # bytes per chunk, hard (a longer line is split)
SNIPPET_MAX = 800  # bytes per find() hit
TITLES_BUDGET = 1400  # bytes of chunk titles in a replace_large() reply
TITLE_MAX = 80  # characters per chunk title
KEEP_SECONDS = 7 * 24 * 3600
MAX_STORE_BYTES = 1024 * 1024  # indexed per output; the rest is cut (full=true has it all)
MAX_TOTAL_BYTES = 16 * 1024 * 1024  # all stored outputs together
MAX_DB_BYTES = 40 * 1024 * 1024  # live pages of the db file (text + FTS index + overhead)
MAX_WAL_BYTES = 4 * 1024 * 1024  # the -wal file is cut back to this after a checkpoint
MAX_JOURNAL_ROWS = 5000
MAX_OUTPUTS = 2000  # stored outputs (rows); oldest evicted first
MAX_CHUNKS = 4000  # chunks per output: each row costs index space the byte count does not show
ROW_OVERHEAD = 64  # bytes charged per chunk toward MAX_STORE_BYTES, on top of title and body
FUTURE_SLACK = 86400  # a created time further ahead than this is forged: it expires at once
PRUNE_EVERY = 256  # age prune on every Nth store (it also runs on open)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS outputs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tool TEXT NOT NULL,
    agent TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    output_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_out ON chunks(output_id, seq);
CREATE TABLE IF NOT EXISTS journal (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent TEXT NOT NULL,
    tool TEXT NOT NULL,
    bytes_in INTEGER NOT NULL,
    bytes_out INTEGER NOT NULL,
    stored INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_journal_agent ON journal(agent, id);
"""

_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS fts_chunks USING fts5(
    title, body, content=chunks, content_rowid=id, tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO fts_chunks(rowid, title, body) VALUES (new.id, new.title, new.body);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO fts_chunks(fts_chunks, rowid, title, body)
    VALUES ('delete', old.id, old.title, old.body);
END;
"""

_conns: Dict[str, sqlite3.Connection] = {}
_fts_ok: Dict[str, bool] = {}


def blen(text: str) -> int:
    """UTF-8 size of text; a lone surrogate counts as one byte instead of raising."""
    return len(text.encode("utf-8", "replace"))


def _db_path() -> str:
    """Where the store lives: the per-workspace data dir (L1), never the repo.

    Creates only that private dir under the data base; the workspace itself is
    not touched, so a missing workspace stays missing."""
    return os.path.join(_state.ws_data_dir(), "context.db")


_reference: Optional[Dict[tuple, Optional[str]]] = None


def _expected_schema() -> Dict[tuple, Optional[str]]:
    """(type, name) -> sql of every object our own code creates, built in memory."""
    global _reference
    if _reference is None:
        m = sqlite3.connect(":memory:")
        m.executescript(_SCHEMA)
        try:
            m.executescript(_FTS)
        except sqlite3.OperationalError:
            pass
        _reference = {(t, n): q for t, n, q in m.execute("SELECT type, name, sql FROM sqlite_master")}
        m.close()
    return _reference


def _check_schema(conn: sqlite3.Connection) -> None:
    """Refuse a db that holds anything but our own objects (tables, columns,
    triggers, views, indexes), so a pre-made file cannot bring its own."""
    ref = _expected_schema()
    for t, n, q in conn.execute("SELECT type, name, sql FROM sqlite_master"):
        if (
            (t == "table" and (n == "sqlite_sequence" or n.startswith("fts_chunks_")))
            or (t == "index" and n.startswith("sqlite_autoindex_"))
        ):
            continue  # sqlite's own bookkeeping and FTS5's shadow tables (nothing else may use these names)
        if (t, n) not in ref or ref[(t, n)] != q:
            raise UnsafePath("context store is not ours")


def _vet_files(path: str) -> None:
    """The db and its sidecars must each be a plain file of ours (sqlite follows symlinks)."""
    for suffix in ("-wal", "-shm", "-journal"):
        if os.path.lexists(path + suffix):
            os.close(open_private(path + suffix, os.O_RDONLY))


def _open(path: str) -> sqlite3.Connection:
    _state.ws_data_dir()  # re-vet the dir right before use: no symlink, 0700, ours
    _vet_files(path)
    os.close(open_private(path, os.O_RDWR | os.O_CREAT, 0o600))  # symlink/foreign/hardlink refused
    conn = sqlite3.connect(path, timeout=5)
    try:
        conn.execute("PRAGMA trusted_schema=OFF")  # a schema's own functions/views stay inert
        _check_schema(conn)
        if conn.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()[0] == 0:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL")  # only settable before the first table
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute(f"PRAGMA journal_size_limit={int(MAX_WAL_BYTES)}")
        conn.executescript(_SCHEMA)
        try:
            conn.executescript(_FTS)
            _fts_ok[path] = True
        except sqlite3.OperationalError:
            _fts_ok[path] = False  # fall back to LIKE search
        conn.row_factory = sqlite3.Row
        _drop_older(conn, time.time() - KEEP_SECONDS)
        _enforce_caps(conn, keep=0)  # a db shipped with the repo may already be over every cap
    except BaseException:
        conn.close()
        raise
    return conn


def _db() -> sqlite3.Connection:
    path = _db_path()
    conn = _conns.get(path)
    if conn is None:
        conn = _open(path)
        _conns[path] = conn
    return conn


def close_all() -> None:
    for c in _conns.values():
        try:
            c.close()
        except Exception:
            pass
    _conns.clear()


# ---------------------------------------------------------------------------
# Chunking: one chunk per record when the output is a list of records,
# otherwise line-aligned pieces. Chunks are never cut mid-line.
# ---------------------------------------------------------------------------

_LIST_KEYS = ("items", "results", "claims", "issues", "recommendations", "messages")


def _record_title(rec: Any, n: int) -> str:
    if isinstance(rec, dict):
        inner = rec.get("issue") if isinstance(rec.get("issue"), dict) else rec
        rid = inner.get("id") or rec.get("tool") or ""
        label = inner.get("title") or inner.get("t") or inner.get("s") or ""
        return _title(f"{rid} {label}".strip() or f"#{n}")
    return f"#{n}"


def _title(t: str) -> str:
    t = " ".join(str(t).split())  # one line
    return t if len(t) <= TITLE_MAX else t[: TITLE_MAX - 3] + "..."


def _body(b: Any) -> str:
    """A body as read back: the file is not trusted, so cut it to CHUNK_MAX bytes here too."""
    b = b if isinstance(b, str) else str(b)
    if len(b) <= CHUNK_MAX // 4 or blen(b) <= CHUNK_MAX:
        return b
    return b.encode("utf-8", "replace")[:CHUNK_MAX].decode("utf-8", "ignore")


def _pieces(line: str) -> List[str]:
    """`line` as pieces of at most CHUNK_MAX bytes, never cutting a character."""
    data = line.encode("utf-8", "replace")
    if len(data) <= CHUNK_MAX:
        return [line]
    out, i = [], 0
    while i < len(data):
        end = min(i + CHUNK_MAX, len(data))
        while end < len(data) and end > i and (data[end] & 0xC0) == 0x80:
            end -= 1  # back up to the start of a character
        out.append(data[i:end].decode("utf-8", "replace"))
        i = end
    return out


def _split_text(text: str, title: str) -> List[tuple]:
    out, cur, size, part = [], [], 0, 1
    for raw in text.splitlines():
        for line in _pieces(raw):
            b = blen(line) + 1
            if cur and size + b > CHUNK_MAX:
                out.append((f"{title} ({part})", "\n".join(cur)))
                cur, size, part = [], 0, part + 1
            cur.append(line)
            size += b
    if cur:
        out.append((f"{title} ({part})" if part > 1 else title, "\n".join(cur)))
    return out


def chunk_output(tool: str, text: str) -> List[tuple]:
    """(title, body) pieces, each body at most CHUNK_MAX bytes."""
    return list(_iter_chunks(tool, text))


def _iter_chunks(tool: str, text: str):
    """chunk_output as a generator: store() stops reading it at the caps, so a
    huge list of tiny records is not turned into a million chunks first."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        yield from _split_text(text, tool)
        return

    records = None
    if isinstance(data, list):
        records = data
    elif isinstance(data, dict):
        for k in _LIST_KEYS:
            if isinstance(data.get(k), list):
                records = data[k]
                break
    if records is None:
        pretty = json.dumps(data, ensure_ascii=False, indent=1)
        yield from _split_text(pretty, tool)
        return

    for n, rec in enumerate(records):
        body = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        title = _record_title(rec, n)
        if blen(body) > CHUNK_MAX:
            yield from _split_text(json.dumps(rec, ensure_ascii=False, indent=1), title)
        else:
            yield (title, body)


# ---------------------------------------------------------------------------
# Store + search
# ---------------------------------------------------------------------------


def _clean(s: str) -> str:
    """sqlite cannot bind a lone surrogate (JSON \\ud800 produces one)."""
    return s.encode("utf-8", "replace").decode("utf-8")


def _cap_chunks(chunks) -> List[tuple]:
    """Keep chunks while the indexed size (bodies, titles and a per-row charge)
    is within MAX_STORE_BYTES and there are at most MAX_CHUNKS of them; say so
    with a last chunk when the rest is cut."""
    kept, used = [], 0
    for t, b in chunks:
        t, b = _clean(t), _clean(b)
        used += blen(b) + blen(t) + ROW_OVERHEAD
        if used > MAX_STORE_BYTES or len(kept) >= MAX_CHUNKS:
            kept.append(("[truncated]", f"Only the first part is indexed ({len(kept)} chunks). Use full=true for all."))
            break
        kept.append((t, b))
    return kept


def store(tool: str, text: str) -> tuple:
    """Index text; return (ref, chunk list). The chunk list ends with a
    "[truncated]" chunk when the output was over MAX_STORE_BYTES."""
    conn = _db()
    chunks = _cap_chunks(_iter_chunks(tool, text))
    with conn:  # one transaction: all of it or none of it
        cur = conn.execute(
            "INSERT INTO outputs(tool, agent, bytes, created) VALUES (?,?,?,?)",
            (tool, _state.AGENT, blen(text), time.time()),
        )
        ref = cur.lastrowid
        conn.executemany(
            "INSERT INTO chunks(output_id, seq, title, body) VALUES (?,?,?,?)",
            [(ref, i, t, b) for i, (t, b) in enumerate(chunks)],
        )
    _maintain(conn, ref)
    return ref, chunks


def _live_bytes(conn: sqlite3.Connection) -> int:
    """Bytes of pages in use (the file may be larger until incremental_vacuum runs)."""
    pages = conn.execute("PRAGMA page_count").fetchone()[0] - conn.execute("PRAGMA freelist_count").fetchone()[0]
    return pages * conn.execute("PRAGMA page_size").fetchone()[0]


def _merge_index(conn: sqlite3.Connection) -> None:
    """Merge the FTS segments (drops tombstones of evicted rows) and free the pages."""
    if _fts_ok.get(_db_path()):
        with conn:
            conn.execute("INSERT INTO fts_chunks(fts_chunks) VALUES('optimize')")
    conn.execute("PRAGMA incremental_vacuum").fetchall()


def _enforce_caps(conn: sqlite3.Connection, keep: int) -> None:
    """Evict the oldest outputs (never `keep`) until there are at most
    MAX_OUTPUTS of them, their indexed size is within MAX_TOTAL_BYTES and the db
    file is within MAX_DB_BYTES (the text cap shrinks by live/MAX_DB_BYTES when the
    file is too big, with 20% margin, so one pass is enough).
    Set-based where the db may be huge (a shipped one), row by row only over
    the at most MAX_OUTPUTS that remain."""
    total, count = conn.execute(
        "SELECT COALESCE(SUM(MIN(bytes, ?)), 0), COUNT(*) FROM outputs", (MAX_STORE_BYTES,)
    ).fetchone()
    text_cap = MAX_TOTAL_BYTES
    live = _live_bytes(conn)
    if live > MAX_DB_BYTES:
        # Evicted rows stay in the FTS index as tombstones until segments merge, so `live`
        # overstates what the outputs need. Merge first, then judge by the real ratio.
        _merge_index(conn)
        live = _live_bytes(conn)
    if live > MAX_DB_BYTES and total:
        text_cap = min(text_cap, int(total * MAX_DB_BYTES / live * 0.8))
    if total <= text_cap and count <= MAX_OUTPUTS:
        return
    with conn:
        if count > MAX_OUTPUTS:
            old = "SELECT id FROM outputs WHERE id != ? ORDER BY id LIMIT ?"
            conn.execute(f"DELETE FROM chunks WHERE output_id IN ({old})", (keep, count - MAX_OUTPUTS))
            conn.execute(f"DELETE FROM outputs WHERE id IN ({old})", (keep, count - MAX_OUTPUTS))
        rows = conn.execute(
            "SELECT id, MIN(bytes, ?) FROM outputs ORDER BY id", (MAX_STORE_BYTES,)
        ).fetchall()
        total = sum(r[1] for r in rows)
        for rid, n in rows:
            if total <= text_cap:
                break
            if rid != keep:
                conn.execute("DELETE FROM chunks WHERE output_id=?", (rid,))
                conn.execute("DELETE FROM outputs WHERE id=?", (rid,))
                total -= n
    conn.execute("PRAGMA incremental_vacuum").fetchall()


def _trim_wal(conn: sqlite3.Connection) -> None:
    """Cut the -wal file back when it grew past MAX_WAL_BYTES (a checkpoint cannot shrink it
    while a reader holds it; the next store tries again)."""
    wal = _db_path() + "-wal"
    try:
        if os.path.getsize(wal) > MAX_WAL_BYTES:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except OSError:
        pass


def _maintain(conn: sqlite3.Connection, keep: int) -> None:
    """After a store: the size caps and, now and then, the age cap. Best
    effort: the output is already stored."""
    try:
        _enforce_caps(conn, keep)
        if keep % PRUNE_EVERY == 0:
            _drop_older(conn, time.time() - KEEP_SECONDS)
        _trim_wal(conn)
        if conn.execute("PRAGMA freelist_count").fetchone()[0] * 4096 > MAX_WAL_BYTES:  # keep the file close to the live size
            conn.execute("PRAGMA incremental_vacuum").fetchall()
    except sqlite3.Error as e:
        log.warning("context store maintenance failed: %s", e)


def _fts_query(q: str) -> str:
    """Words OR-ed, each quoted, so punctuation never breaks FTS syntax."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in q).split() if w]
    return " OR ".join(f'"{w}"' for w in words)


def _like_escape(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search(query: str, ref: Optional[int] = None, limit: int = 5) -> List[dict]:
    """Best matches among the caller's own stored output (optionally one ref)."""
    conn = _db()
    q = _fts_query(query)
    if not q:
        return []
    where, params = " AND o.agent = ?", [q, _state.AGENT]
    if ref is not None:
        where += " AND c.output_id = ?"
        params.append(ref)
    params.append(limit)
    if _fts_ok.get(_db_path()):
        rows = conn.execute(
            "SELECT c.output_id, c.seq, c.title, c.body, bm25(fts_chunks) AS score "
            "FROM fts_chunks f JOIN chunks c ON c.id = f.rowid "
            "JOIN outputs o ON o.id = c.output_id "
            f"WHERE fts_chunks MATCH ?{where} ORDER BY score LIMIT ?",
            params,
        ).fetchall()
    else:
        like = f"%{_like_escape(query)}%"  # % and _ in the query are plain characters
        rows = conn.execute(
            "SELECT c.output_id, c.seq, c.title, c.body, 0 AS score FROM chunks c "
            "JOIN outputs o ON o.id = c.output_id "
            f"WHERE (c.title LIKE ? ESCAPE '\\' OR c.body LIKE ? ESCAPE '\\'){where} "
            "ORDER BY c.id DESC LIMIT ?",
            [like, like] + params[1:],
        ).fetchall()
    return [
        {"ref": r["output_id"], "seq": r["seq"], "title": _title(r["title"]), "body": _body(r["body"])}
        for r in rows
    ]


def get_chunk(ref: int, seq: int) -> Optional[dict]:
    """One chunk of the caller's own output; None for a missing one and for
    someone else's (the two cannot be told apart). A chunk over CHUNK_MAX
    (left by an older version) comes back cut, with `truncated`."""
    r = _db().execute(
        "SELECT c.title, c.body FROM chunks c JOIN outputs o ON o.id = c.output_id "
        "WHERE c.output_id=? AND c.seq=? AND o.agent=?",
        (ref, seq, _state.AGENT),
    ).fetchone()
    if r is None:
        return None
    hit = {"ref": ref, "seq": seq, "title": _title(r["title"]), "body": _body(r["body"])}
    if blen(r["body"]) > CHUNK_MAX:
        hit["truncated"] = True
    return hit


def _fit(hits: List[dict], budget: int) -> List[dict]:
    """Whole chunks in reading order until the byte budget is used."""
    out, used = [], 0
    for h in hits:
        b = blen(h["body"])
        if used + b > budget:
            continue  # a smaller one may still fit
        out.append(h)
        used += b
    return sorted(out, key=lambda h: h["seq"])


def replace_large(tool: str, text: str, intent: str = "") -> Optional[dict]:
    """If text is over the cap, store it and return the compact stand-in."""
    size = blen(text)
    if size <= OUTPUT_CAP:
        return None
    ref, chunks = store(tool, text)
    if intent.strip():
        hits = search(intent, ref=ref, limit=10)
    else:
        hits = [{"ref": ref, "seq": i, "title": t, "body": b} for i, (t, b) in enumerate(chunks)]
    shown = _fit(hits, RETURN_BUDGET)
    titles, used = [], 0
    for t, _ in chunks[:30]:
        used += len(t) + 4
        if used > TITLES_BUDGET:
            break
        titles.append(t)
    return {
        "stored": ref,
        "bytes": size,
        "chunks": len(chunks),
        "titles": titles,
        "matches": [{"seq": h["seq"], "title": h["title"], "body": h["body"]} for h in shown],
        "hint": f"Output was {size} B; kept out of context. find(query, ref={ref}) for more"
        + ("" if intent else ", or pass intent= to pick what you need")
        + ", or full=true to get it all.",
    }


# ---------------------------------------------------------------------------
# Journal + stats
# ---------------------------------------------------------------------------


def log_call(tool: str, bytes_in: int, bytes_out: int, stored: bool, error: str = "") -> None:
    try:
        conn = _db()
        conn.execute(
            "INSERT INTO journal(agent, tool, bytes_in, bytes_out, stored, error, created) "
            "VALUES (?,?,?,?,?,?,?)",
            (_state.AGENT, tool, bytes_in, bytes_out, int(stored), error[:300] or None, time.time()),
        )
        # Ids only grow, so "everything but the newest N" is one cheap range delete.
        conn.execute(
            "DELETE FROM journal WHERE id <= (SELECT MAX(id) FROM journal) - ?", (MAX_JOURNAL_ROWS,)
        )
        conn.commit()
    except Exception:
        pass


def recent_errors(limit: int = 3) -> List[dict]:
    try:
        rows = _db().execute(
            "SELECT tool, error FROM journal WHERE agent=? AND error IS NOT NULL "
            "ORDER BY id DESC LIMIT ?",
            (_state.AGENT, limit),
        ).fetchall()
        return [{"tool": r["tool"], "error": r["error"]} for r in rows]
    except Exception:
        return []


def stats() -> dict:
    try:
        rows = _db().execute(
            "SELECT tool, COUNT(*) n, SUM(bytes_in) raw, SUM(bytes_out) sent, SUM(stored) kept "
            "FROM journal WHERE agent=? GROUP BY tool ORDER BY raw DESC",
            (_state.AGENT,),
        ).fetchall()
    except Exception:
        return {}
    raw = sum(r["raw"] or 0 for r in rows)
    sent = sum(r["sent"] or 0 for r in rows)
    return {
        "calls": sum(r["n"] for r in rows),
        "raw_bytes": raw,
        "sent_bytes": sent,
        "saved_pct": round(100 * (raw - sent) / raw, 1) if raw else 0.0,
        "by_tool": [
            {"tool": r["tool"], "calls": r["n"], "raw": r["raw"], "sent": r["sent"], "stored": r["kept"]}
            for r in rows[:8]
        ],
    }


def _drop_older(conn: sqlite3.Connection, cutoff: float) -> int:
    """Delete outputs (with their chunks) and journal rows created before `cutoff`."""
    future = time.time() + FUTURE_SLACK  # a forged "created" must not make a row immortal
    with conn:
        conn.execute(
            "DELETE FROM chunks WHERE output_id IN "
            "(SELECT id FROM outputs WHERE created < ? OR created > ?)", (cutoff, future)
        )
        n = conn.execute("DELETE FROM outputs WHERE created < ? OR created > ?", (cutoff, future)).rowcount
        conn.execute("DELETE FROM journal WHERE created < ? OR created > ?", (cutoff, future))
    return n


def _compact(conn: sqlite3.Connection) -> None:
    """Hand freed pages back to the file system. A db made by an older version
    cannot do that (auto_vacuum off), so it is rebuilt once with VACUUM."""
    try:
        if conn.execute("PRAGMA auto_vacuum").fetchone()[0] == 0:
            conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
            conn.execute("VACUUM")
        else:
            conn.execute("PRAGMA incremental_vacuum").fetchall()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.Error as e:  # another process holds the file: the next prune will do it
        log.warning("context store compaction skipped: %s", e)


def prune(older_than: float = KEEP_SECONDS) -> int:
    """Drop stored outputs and journal rows older than `older_than` seconds,
    then shrink the file. Returns the number of outputs dropped."""
    conn = _db()
    n = _drop_older(conn, time.time() - float(older_than))
    _compact(conn)
    return n
