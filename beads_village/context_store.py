"""Keep big tool output out of the agent's context (ideas from context-mode).

- Run, then replace: a tool result over OUTPUT_CAP is chunked and indexed in
  SQLite FTS5; the agent gets only the best-matching chunks plus a ref.
- find(query, ref?) searches stored output later (BM25), whole chunks only.
- A small journal (tool, bytes, errors) feeds stats and the resume() block.

Everything lives in <workspace>/.mail/context.db (gitignored), WAL mode.
"""

import json
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional

from . import state as _state

OUTPUT_CAP = 4096  # bytes; larger results are stored and replaced
RETURN_BUDGET = 1200  # bytes of matching chunks shown instead
CHUNK_MAX = 1024  # bytes per chunk
SNIPPET_MAX = 800  # bytes per find() hit
KEEP_SECONDS = 7 * 24 * 3600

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


def _db_path() -> str:
    d = os.path.join(_state.WS, ".mail")
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, "context.db")


def _db() -> sqlite3.Connection:
    path = _db_path()
    conn = _conns.get(path)
    if conn is None:
        conn = sqlite3.connect(path, timeout=5)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(_SCHEMA)
        try:
            conn.executescript(_FTS)
            _fts_ok[path] = True
        except sqlite3.OperationalError:
            _fts_ok[path] = False  # fall back to LIKE search
        conn.row_factory = sqlite3.Row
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
        return f"{rid} {label}".strip() or f"#{n}"
    return f"#{n}"


def _split_text(text: str, title: str) -> List[tuple]:
    out, cur, size, part = [], [], 0, 1
    for line in text.splitlines():
        b = len(line.encode()) + 1
        if cur and size + b > CHUNK_MAX:
            out.append((f"{title} ({part})", "\n".join(cur)))
            cur, size, part = [], 0, part + 1
        cur.append(line)
        size += b
    if cur:
        out.append((f"{title} ({part})" if part > 1 else title, "\n".join(cur)))
    return out


def chunk_output(tool: str, text: str) -> List[tuple]:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        return _split_text(text, tool)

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
        return _split_text(pretty, tool)

    chunks = []
    for n, rec in enumerate(records):
        body = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        title = _record_title(rec, n)
        if len(body.encode()) > CHUNK_MAX:
            chunks.extend(_split_text(json.dumps(rec, ensure_ascii=False, indent=1), title))
        else:
            chunks.append((title, body))
    return chunks


# ---------------------------------------------------------------------------
# Store + search
# ---------------------------------------------------------------------------


def store(tool: str, text: str) -> tuple:
    """Index text; return (ref, chunk list)."""
    conn = _db()
    chunks = chunk_output(tool, text)
    cur = conn.execute(
        "INSERT INTO outputs(tool, agent, bytes, created) VALUES (?,?,?,?)",
        (tool, _state.AGENT, len(text.encode()), time.time()),
    )
    ref = cur.lastrowid
    conn.executemany(
        "INSERT INTO chunks(output_id, seq, title, body) VALUES (?,?,?,?)",
        [(ref, i, t, b) for i, (t, b) in enumerate(chunks)],
    )
    conn.commit()
    return ref, chunks


def _fts_query(q: str) -> str:
    """Words OR-ed, each quoted, so punctuation never breaks FTS syntax."""
    words = [w for w in "".join(c if c.isalnum() else " " for c in q).split() if w]
    return " OR ".join(f'"{w}"' for w in words)


def search(query: str, ref: Optional[int] = None, limit: int = 5) -> List[dict]:
    conn = _db()
    q = _fts_query(query)
    if not q:
        return []
    where, params = "", [q]
    if ref is not None:
        where = " AND c.output_id = ?"
        params.append(ref)
    params.append(limit)
    if _fts_ok.get(_db_path()):
        rows = conn.execute(
            "SELECT c.output_id, c.seq, c.title, c.body, bm25(fts_chunks) AS score "
            "FROM fts_chunks f JOIN chunks c ON c.id = f.rowid "
            f"WHERE fts_chunks MATCH ?{where} ORDER BY score LIMIT ?",
            params,
        ).fetchall()
    else:
        like = f"%{query}%"
        rows = conn.execute(
            "SELECT c.output_id, c.seq, c.title, c.body, 0 AS score FROM chunks c "
            f"WHERE (c.title LIKE ? OR c.body LIKE ?){where} "
            "ORDER BY c.id DESC LIMIT ?",
            [like, like] + params[1:],
        ).fetchall()
    return [
        {"ref": r["output_id"], "seq": r["seq"], "title": r["title"], "body": r["body"]}
        for r in rows
    ]


def get_chunk(ref: int, seq: int) -> Optional[dict]:
    r = _db().execute(
        "SELECT title, body FROM chunks WHERE output_id=? AND seq=?", (ref, seq)
    ).fetchone()
    return {"ref": ref, "seq": seq, "title": r["title"], "body": r["body"]} if r else None


def _fit(hits: List[dict], budget: int) -> List[dict]:
    """Whole chunks in reading order until the byte budget is used."""
    out, used = [], 0
    for h in hits:
        b = len(h["body"].encode())
        if used + b > budget:
            continue  # a smaller one may still fit
        out.append(h)
        used += b
    return sorted(out, key=lambda h: h["seq"])


def replace_large(tool: str, text: str, intent: str = "") -> Optional[dict]:
    """If text is over the cap, store it and return the compact stand-in."""
    size = len(text.encode())
    if size <= OUTPUT_CAP:
        return None
    ref, chunks = store(tool, text)
    if intent.strip():
        hits = search(intent, ref=ref, limit=10)
    else:
        hits = [{"ref": ref, "seq": i, "title": t, "body": b} for i, (t, b) in enumerate(chunks)]
    shown = _fit(hits, RETURN_BUDGET)
    return {
        "stored": ref,
        "bytes": size,
        "chunks": len(chunks),
        "titles": [t for t, _ in chunks[:30]],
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


def prune(older_than: float = KEEP_SECONDS) -> int:
    """Drop stored outputs and journal rows older than the cutoff."""
    conn = _db()
    cutoff = time.time() - older_than
    ids = [r[0] for r in conn.execute("SELECT id FROM outputs WHERE created < ?", (cutoff,))]
    for i in ids:
        conn.execute("DELETE FROM chunks WHERE output_id=?", (i,))
    conn.execute("DELETE FROM outputs WHERE created < ?", (cutoff,))
    conn.execute("DELETE FROM journal WHERE created < ?", (cutoff,))
    conn.commit()
    return len(ids)
