"""Lane L5 (protocol, batch, context store): one test per audit finding.

E1 E5 E10 drive the real server over stdio (a subprocess), because the bug is
the process dying, which an in-process call cannot show. Everything runs in a
scratch dir; nothing touches ~/.beads or ~/.beads-village.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

REPO = str(Path(__file__).resolve().parent.parent)


# ---------------------------------------------------------------- stdio harness

def _ddir() -> Path:
    """The store's private data dir (state.ws_data_dir(), outside the repo)."""
    return Path(os.path.dirname(cs._db_path()))


def _env(root: str) -> dict:
    env = dict(os.environ)
    env.update(
        HOME=root,
        BEADS_WS=root,
        BEADS_VILLAGE_BASE=os.path.join(root, "village"),
        BEADS_DIR=os.path.join(root, "no-such", ".beads"),
        BEADS_AGENT="agent-l5",
        PYTHONPATH=REPO,
        PYTHONDONTWRITEBYTECODE="1",
    )
    env.pop("BEADS_DB", None)
    return env


def _line(obj) -> bytes:
    return json.dumps(obj).encode() + b"\n"


def _ping(i) -> bytes:
    return _line({"jsonrpc": "2.0", "id": i, "method": "ping"})


def _talk(payload: bytes, timeout: float = 60):
    """Send raw bytes to a fresh server, close stdin, return (replies, proc rusage)."""
    with tempfile.TemporaryDirectory(prefix="bv-l5-") as root:
        root = os.path.realpath(root)
        p = subprocess.Popen(
            [sys.executable, "-m", "beads_village.server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=root, env=_env(root),
        )
        try:
            out, err = p.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise
        replies = [json.loads(x) for x in out.splitlines() if x.strip()]
        return replies, p.returncode, err.decode(errors="replace")


# ---------------------------------------------------------------- E1


def test_e1_unhashable_tool_name_does_not_kill_server():
    rep, rc, err = _talk(
        _line({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": [1]}}) + _ping(2)
    )
    assert rc == 0, err[-500:]
    assert rep[0]["error"]["code"] == -32602
    assert rep[-1] == {"jsonrpc": "2.0", "id": 2, "result": {}}


def test_e1_unhashable_resource_uri_does_not_kill_server():
    reqs = b"".join(
        _line({"jsonrpc": "2.0", "id": i, "method": "resources/read", "params": {"uri": u}})
        for i, u in enumerate([[1], {"a": 1}, 5, None, True], start=1)
    )
    rep, rc, err = _talk(reqs + _ping(99))
    assert rc == 0, err[-500:]
    assert [r["id"] for r in rep] == [1, 2, 3, 4, 5, 99]
    assert all("error" in r for r in rep[:5])
    assert rep[-1]["result"] == {}


def test_e1_deeply_nested_json_does_not_kill_server():
    deep = b"[" * 200000 + b"\n"
    deep_obj = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":' + b"[" * 100000 + b"\n"
    rep, rc, err = _talk(deep + deep_obj + _ping(3))
    assert rc == 0, err[-500:]
    assert rep[-1] == {"jsonrpc": "2.0", "id": 3, "result": {}}


def test_e1_deep_but_parseable_id_is_refused_not_echoed():
    nested = "[" * 900 + "]" * 900
    raw = ('{"jsonrpc":"2.0","id":%s,"method":"ping"}\n' % nested).encode()
    rep, rc, err = _talk(raw + _ping(3))
    assert rc == 0, err[-500:]
    assert rep[0]["id"] is None and rep[0]["error"]["code"] == -32600
    assert rep[-1]["id"] == 3


@pytest.mark.parametrize("bad_id", ['true', '[1]', '{"a":1}', '1.5'])
def test_e1_non_scalar_request_id_is_invalid_request(bad_id):
    raw = ('{"jsonrpc":"2.0","id":%s,"method":"ping"}\n' % bad_id).encode()
    rep, rc, _ = _talk(raw + _ping(2))
    assert rc == 0
    assert rep[0]["id"] is None and rep[0]["error"]["code"] == -32600
    assert rep[-1]["id"] == 2


def test_e1_non_string_method_is_invalid_request():
    rep, rc, _ = _talk(_line({"jsonrpc": "2.0", "id": 1, "method": [1]}) + _ping(2))
    assert rc == 0
    assert rep[0]["error"]["code"] == -32600 and rep[0]["id"] == 1
    assert rep[-1]["id"] == 2


def test_e1_error_text_never_echoes_a_huge_name_or_uri_or_method():
    big = "x" * 100000
    reqs = (
        _line({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": big}})
        + _line({"jsonrpc": "2.0", "id": 2, "method": "resources/read", "params": {"uri": big}})
        + _line({"jsonrpc": "2.0", "id": 3, "method": big})
    )
    rep, rc, _ = _talk(reqs)
    assert rc == 0 and len(rep) == 3
    for r in rep:
        assert len(r["error"]["message"]) < 2000, r["id"]


def test_e1_handler_crash_answers_internal_error_and_loop_survives(monkeypatch):
    from beads_village import server

    async def boom(*a, **k):
        raise RuntimeError("secret /home/x/path")

    monkeypatch.setattr(server, "_dispatch", boom)
    import asyncio

    raw = _line({"jsonrpc": "2.0", "id": 7, "method": "ping"})
    resp = asyncio.new_event_loop().run_until_complete(server.handle_line(raw))
    assert resp["id"] == 7 and resp["error"]["code"] == -32603
    assert "secret" not in json.dumps(resp)


def test_e1_deep_but_parseable_arguments_do_not_kill_server():
    deep = "[" * 900 + "]" * 900
    reqs = b"".join(
        ('{"jsonrpc":"2.0","id":%d,"method":"tools/call","params":{"name":"%s","arguments":%s}}\n' % (i, n, a)).encode()
        for i, (n, a) in enumerate([
            ("batch", '{"ops":%s}' % deep),
            ("batch", '{"ops":[{"tool":"show","args":{"id":%s}}]}' % deep),
            ("add", '{"title":%s}' % deep),
            ("ls", deep),
            ("find", '{"query":%s}' % deep),
        ], start=1)
    )
    rep, rc, err = _talk(reqs + _ping(99))
    assert rc == 0, err[-300:]
    assert [r["id"] for r in rep] == [1, 2, 3, 4, 5, 99]


def test_e1_last_line_without_newline_is_still_answered():
    rep, rc, _ = _talk(b'{"jsonrpc":"2.0","id":1,"method":"ping"}')
    assert rc == 0 and rep == [{"jsonrpc": "2.0", "id": 1, "result": {}}]


def test_e1_client_closing_stdout_ends_the_loop_quietly():
    rd = __import__("io").BytesIO(_ping(1) + _ping(2))

    class Gone:
        def write(self, b):
            raise BrokenPipeError()

        def flush(self):
            pass

    server.serve(rd, Gone())  # returns, does not raise


# ---------------------------------------------------------------- E10


@pytest.mark.parametrize(
    "junk",
    [b"{not json\n", b"\xff\xfe\xfd\n", b'{"id":1,"method":"ping"\n', b"{'id':1}\n",
     b'{"jsonrpc":"2.0","id":NaN,"method":"ping"}\n', b'{"id":1e999,"method":"ping"}\n'],
)
def test_e10_parse_error_answers_32700_with_null_id(junk):
    rep, rc, err = _talk(junk + _ping(2))
    assert rc == 0, err[-300:]
    assert rep[0]["id"] is None and rep[0]["error"]["code"] == -32700
    assert rep[-1]["id"] == 2


def test_e10_blank_lines_get_no_reply():
    rep, rc, _ = _talk(b"\n   \n\r\n" + _ping(1))
    assert rc == 0 and [r["id"] for r in rep] == [1]


def test_e10_batch_array_and_scalar_get_invalid_request():
    rep, rc, _ = _talk(b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]\n5\n"x"\nnull\n' + _ping(2))
    assert rc == 0
    assert [r["error"]["code"] for r in rep[:4]] == [-32600] * 4
    assert rep[-1]["id"] == 2


# ---------------------------------------------------------------- E5


def test_e5_oversize_line_gets_error_then_server_resyncs():
    from beads_village import server

    cap = server.MAX_LINE_BYTES
    big = b'{"jsonrpc":"2.0","id":1,"method":"ping","pad":"' + b"a" * (cap + 1000) + b'"}\n'
    rep, rc, err = _talk(_ping(0) + big + _ping(2) + big + _ping(3))
    assert rc == 0, err[-300:]
    assert [r.get("id") for r in rep] == [0, None, 2, None, 3]
    assert rep[1]["error"]["code"] == -32600 and rep[3]["error"]["code"] == -32600
    assert "result" in rep[2] and "result" in rep[4]


def test_e5_oversize_line_at_eof_without_newline():
    from beads_village import server

    big = b"a" * (server.MAX_LINE_BYTES * 2)
    rep, rc, _ = _talk(_ping(1) + big)
    assert rc == 0
    assert rep[0]["id"] == 1 and rep[-1]["error"]["code"] == -32600


def test_e5_line_exactly_at_the_limit_is_still_served():
    from beads_village import server

    head = b'{"jsonrpc":"2.0","id":1,"method":"ping","x":"'
    tail = b'"}'
    pad = server.MAX_LINE_BYTES - 1 - len(head) - len(tail)  # +1 for the newline
    rep, rc, _ = _talk(head + b"a" * pad + tail + b"\n" + _ping(2))
    assert rc == 0
    assert [r["id"] for r in rep] == [1, 2] and "result" in rep[0]


def _server_peak_rss_mb(huge_mib):
    """Peak RSS (MB) of a server child fed `huge_mib` MiB on one line, then a ping."""
    import resource  # noqa: F401  (Linux only)
    import threading

    with tempfile.TemporaryDirectory(prefix="bv-l5-") as root:
        root = os.path.realpath(root)
        p = subprocess.Popen(
            [sys.executable, "-m", "beads_village.server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=root, env=_env(root),
        )

        def feed():
            try:
                chunk = b"a" * (1 << 20)
                p.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"ping","x":"')
                for _ in range(huge_mib):
                    p.stdin.write(chunk)
                p.stdin.write(b'"}\n' + _ping(2))
                p.stdin.close()
            except BrokenPipeError:
                pass

        t = threading.Thread(target=feed)
        t.start()
        out = p.stdout.read()
        t.join()
        _, status, ru = os.wait4(p.pid, 0)
        p.returncode = 0
        assert [json.loads(x).get("id") for x in out.splitlines()] == ([None, 2] if huge_mib > 8 else [1, 2])
        return ru.ru_maxrss / 1024


def test_e5_memory_stays_flat_for_a_huge_line():
    if not sys.platform.startswith("linux"):
        pytest.skip("ru_maxrss in KiB is Linux only")
    # A forked child's ru_maxrss starts at the PARENT's RSS, so an absolute bound depends on how
    # big the pytest process is when this test runs (it flaked at 123 MB in the full merged suite
    # and was 60 MB alone). Compare with a small-line run measured the same way instead.
    base = _server_peak_rss_mb(1)
    huge = _server_peak_rss_mb(96)  # 96 MiB, 12x the cap
    # Before the fix this was ~1.1 GB per 100 MB. The old absolute bound (120 MB) left 60 MB
    # over a ~60 MB interpreter; keep that headroom.
    assert huge - base < 60, f"{huge:.0f} MB vs {base:.0f} MB for a small line"


def test_e5_read_line_never_asks_for_more_than_the_cap():
    import io

    from beads_village import server

    asked = []

    class Spy(io.BytesIO):
        def readline(self, size=-1):
            asked.append(size)
            return super().readline(size)

    s = Spy(b"a" * 5000 + b"\n" + b"ok\n")
    line, oversize = server.read_line(s, 1000)
    assert oversize and line is None
    assert asked and all(0 < n <= 1001 for n in asked)
    assert server.read_line(s, 1000) == (b"ok\n", False)
    assert server.read_line(s, 1000) == (None, False)  # EOF


# ================================================================ context store
# These use the shared `ws` / `agent` fixtures (scratch dir outside $HOME).

import asyncio
import sqlite3

from beads_village import context_store as cs
from beads_village import server
from beads_village import state as st


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _rows(sql, *a):
    return cs._db().execute(sql, a).fetchall()


def _blob(i, n=50_000):
    """Distinct, line-aligned text of about n bytes (so chunking splits it)."""
    return "\n".join(f"out{i} line {k} " + "z" * 60 for k in range(n // 70))


def _patch(monkeypatch, **kw):
    for k, v in kw.items():
        monkeypatch.setattr(cs, k, v, raising=False)  # an old tree has no such cap: the test then fails on behaviour


# ---------------------------------------------------------------- E2


def test_e2_total_size_cap_evicts_oldest_on_store(ws, agent, monkeypatch):
    _patch(monkeypatch, MAX_TOTAL_BYTES=300_000)
    refs = [cs.store("show", _blob(i))[0] for i in range(20)]  # 1 MB offered
    live = [r[0] for r in _rows("SELECT id FROM outputs ORDER BY id")]
    assert live and live[-1] == refs[-1], "newest output must survive"
    assert refs[0] not in live, "oldest output must be evicted"
    assert sum(r[0] for r in _rows("SELECT bytes FROM outputs")) <= 300_000
    assert _rows("SELECT COUNT(*) FROM chunks WHERE output_id=?", refs[0])[0][0] == 0
    # the FTS index went with the rows
    assert cs.search("out0", limit=5) == []


def test_e2_one_output_is_cut_at_the_per_output_cap(ws, agent, monkeypatch):
    _patch(monkeypatch, MAX_STORE_BYTES=100_000)
    ref, chunks = cs.store("show", _blob(1, 400_000))
    stored = _rows("SELECT SUM(length(body)) FROM chunks WHERE output_id=?", ref)[0][0]
    assert stored < 130_000
    assert chunks[-1][0] == "[truncated]"
    rep = cs.replace_large("ls", _blob(2, 400_000))
    assert rep["bytes"] > 100_000 and rep["chunks"] < 200


def test_e2_old_rows_are_pruned_on_open_without_cleanup(ws, agent):
    ref, _ = cs.store("show", _blob(1, 6000))
    cs._db().execute("UPDATE outputs SET created = created - ?", (30 * 86400,))
    cs._db().execute("INSERT INTO journal(agent,tool,bytes_in,bytes_out,stored,created) VALUES ('a','t',1,1,0,1.0)")
    cs._db().commit()
    cs.close_all()  # a new server process opens the same file
    assert _rows("SELECT COUNT(*) FROM outputs")[0][0] == 0
    assert _rows("SELECT COUNT(*) FROM chunks")[0][0] == 0
    assert _rows("SELECT COUNT(*) FROM journal WHERE created < 100")[0][0] == 0


def test_e2_journal_is_capped_by_row_count(ws, agent, monkeypatch):
    _patch(monkeypatch, MAX_JOURNAL_ROWS=50)
    for i in range(400):
        cs.log_call("ls", 10, 10, False)
    assert _rows("SELECT COUNT(*) FROM journal")[0][0] <= 50


def test_e2_prune_signature_and_result(ws, agent):
    ref, _ = cs.store("show", _blob(1, 6000))
    cs._db().execute("UPDATE outputs SET created = created - 100")
    cs._db().commit()
    assert cs.prune(older_than=50) == 1  # lane L2's cleanup(days) calls it like this
    assert cs.prune(50.0) == 0
    assert cs.prune() == 0


# ---------------------------------------------------------------- E11


def _file_size(path):
    return os.path.getsize(path)


def test_e11_prune_gives_the_space_back(ws, agent):
    for i in range(8):
        cs.store("show", _blob(i, 200_000))
    path = cs._db_path()
    cs._db().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    big = _file_size(path)
    assert big > 400_000
    cs._db().execute("UPDATE outputs SET created = 1.0")
    cs._db().commit()
    assert cs.prune(older_than=10) == 8
    assert _file_size(path) < big / 4, (big, _file_size(path))
    assert _file_size(path + "-wal") < 100_000 if os.path.exists(path + "-wal") else True


def test_e11_prune_converts_a_legacy_db_that_cannot_shrink(ws, agent):
    """A db made by the old code has auto_vacuum=0: freed pages stay in the file."""
    path = cs._db_path()  # also creates the 0700 data dir
    raw = sqlite3.connect(path)
    raw.executescript(cs._SCHEMA)
    raw.executescript(cs._FTS)
    raw.execute("INSERT INTO outputs(tool,agent,bytes,created) VALUES ('t','agent-test',1,?)",
                (time.time() - 100,))
    raw.executemany("INSERT INTO chunks(output_id,seq,title,body) VALUES (1,?,?,?)",
                    [(i, "t", "x" * 900) for i in range(3000)])
    raw.commit()
    assert raw.execute("PRAGMA auto_vacuum").fetchone()[0] == 0
    raw.close()
    big = _file_size(path)
    assert cs.prune(older_than=10) == 1
    assert _file_size(path) < big / 4


def test_e11_new_db_uses_incremental_auto_vacuum(ws, agent):
    cs._db()
    assert _rows("PRAGMA auto_vacuum")[0][0] == 2


def test_e11_like_fallback_treats_percent_and_underscore_literally(ws, agent):
    ref, _ = cs.store("show", "eaz and 1000 apples\n" * 400)
    cs._fts_ok[cs._db_path()] = False  # as if FTS5 were not built in
    assert cs.search("e_z") == []  # `_` used to match any one character
    assert cs.search("100%") == []  # `%` used to match anything
    assert cs.search("e%z") == []
    assert cs.search("eaz") != [] and cs.search("1000 apples") != []
    assert cs.search("a\\") == []  # a lone backslash is not an escape either


# ---------------------------------------------------------------- E6


def test_e6_a_long_line_is_hard_split(ws):
    text = "a" * 100_000
    chunks = cs.chunk_output("show", text)
    assert all(len(b.encode()) <= cs.CHUNK_MAX for _, b in chunks)
    assert "".join(b for _, b in chunks) == text


def test_e6_hard_split_never_cuts_a_character(ws):
    text = "é" * 60_000 + "\n" + "𝄞" * 30_000
    chunks = cs.chunk_output("show", text)
    assert all(len(b.encode()) <= cs.CHUNK_MAX for _, b in chunks)
    assert "".join(b for _, b in chunks).replace("\n", "") == text.replace("\n", "")


def test_e6_json_record_with_a_huge_value_is_split(ws):
    text = json.dumps({"items": [{"id": "x-1", "title": "t", "desc": "q" * 100_000}]})
    chunks = cs.chunk_output("ls", text)
    assert all(len(b.encode()) <= cs.CHUNK_MAX for _, b in chunks)


def test_e6_titles_are_short(ws):
    text = json.dumps({"items": [{"id": "x-1", "title": "T" * 100_000, "desc": "q" * 5000}]})
    assert all(len(t) <= 90 for t, _ in cs.chunk_output("ls", text))
    rep = cs.replace_large("ls", text)
    assert len(json.dumps(rep)) < cs.OUTPUT_CAP


def test_e6_lone_surrogate_text_can_be_stored(ws, agent):
    text = ("line \ud800 end\n" * 600)
    rep = cs.replace_large("show", text)
    assert rep and rep["chunks"] >= 1


def test_e6_find_ref_seq_never_exceeds_the_reply_cap_even_for_a_legacy_chunk(ws, agent):
    from beads_village.tools.context import tool_find

    ref, _ = cs.store("show", _blob(1, 6000))
    cs._db().execute("UPDATE chunks SET body=? WHERE output_id=? AND seq=0", ("B" * 103_000, ref))
    cs._db().commit()  # what the old chunker could leave behind
    out = _run(tool_find({"ref": ref, "seq": 0}))
    assert len(out.encode()) < cs.OUTPUT_CAP
    assert json.loads(out).get("truncated") is True


def test_e6_find_search_reply_stays_under_the_cap(ws, agent):
    from beads_village.tools.context import tool_find

    ref, _ = cs.store("show", "\n".join("needle " + "w" * 900 for _ in range(60)))
    out = _run(tool_find({"query": "needle", "limit": 10}))
    assert len(out.encode()) < cs.OUTPUT_CAP, len(out)
    assert json.loads(out)["hits"]


# ---------------------------------------------------------------- E7 / E3 (makedirs side effect only)


def test_e3_db_path_and_log_call_create_nothing_for_a_missing_workspace(tmp_path, monkeypatch):
    missing = tmp_path / "nope" / "a" / "b"
    monkeypatch.setattr(st, "WS", str(missing))
    cs.close_all()
    path = cs._db_path()
    cs.log_call("ls", 1, 1, False)
    # The store lives under the data base now (wiring with L1), so it works without the
    # workspace, and still creates nothing at the workspace path.
    assert cs.stats()["calls"] == 1
    assert not (tmp_path / "nope").exists()
    assert not path.startswith(str(missing))


def test_e7_symlinked_data_dir_is_refused(ws, agent, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside")
    d = _ddir()
    os.rmdir(d)
    os.symlink(outside, d)
    with pytest.raises(Exception):
        cs.store("show", _blob(1, 6000))
    assert list(outside.iterdir()) == []


def test_e7_symlinked_context_db_is_refused(ws, agent, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "victim.db"
    victim = sqlite3.connect(outside)  # a REAL sqlite file elsewhere: the old code wrote our tables into it
    victim.execute("CREATE TABLE precious (x)")
    victim.commit()
    victim.close()
    os.symlink(outside, _ddir() / "context.db")
    with pytest.raises(Exception):
        cs.store("show", _blob(1, 6000))
    names = [r[0] for r in sqlite3.connect(outside).execute("SELECT name FROM sqlite_master")]
    assert names == ["precious"]


def test_e7_symlinked_wal_sidecar_is_refused(ws, agent, tmp_path_factory):
    outside = tmp_path_factory.mktemp("outside") / "wal-target"
    outside.write_bytes(b"precious")
    os.symlink(outside, _ddir() / "context.db-wal")
    with pytest.raises(Exception):
        cs.store("show", _blob(1, 6000))
    assert outside.read_bytes() == b"precious"


def test_e7_hardlinked_context_db_is_refused(ws, agent, tmp_path_factory):
    other = ws.parent / "orig.db"  # same file system: a hard link needs it
    other.write_bytes(b"")
    os.link(other, _ddir() / "context.db")
    with pytest.raises(Exception):
        cs.store("show", _blob(1, 6000))


@pytest.mark.parametrize("hostile_sql", [
    "CREATE TABLE chunks (id INTEGER PRIMARY KEY, output_id INT, seq INT, title TEXT, body TEXT, extra TEXT)",
    "CREATE TABLE outputs (id INTEGER PRIMARY KEY, nope TEXT)",
    "CREATE TABLE evil (x)",
    "CREATE VIEW v AS SELECT 1",
])
def test_e7_premade_db_with_a_foreign_schema_is_refused(ws, agent, hostile_sql):
    db = sqlite3.connect(_ddir() / "context.db")
    db.execute(hostile_sql)
    db.commit()
    db.close()
    with pytest.raises(Exception):
        cs.store("show", _blob(1, 6000))
    cs.close_all()
    names = [r[0] for r in sqlite3.connect(_ddir() / "context.db").execute("SELECT name FROM sqlite_master")]
    assert "journal" not in names, "a foreign db must be left as it was"


def test_e7_premade_db_with_a_hostile_trigger_is_refused(ws, agent):
    db = sqlite3.connect(_ddir() / "context.db")
    db.executescript(cs._SCHEMA)
    db.executescript("CREATE TRIGGER evil AFTER INSERT ON chunks BEGIN DELETE FROM outputs; END;")
    db.commit()
    db.close()
    with pytest.raises(Exception):
        cs.store("show", _blob(1, 6000))


def test_e7_a_db_made_by_the_old_code_still_opens(ws, agent):
    db = sqlite3.connect(_ddir() / "context.db")
    db.executescript(cs._SCHEMA)
    db.executescript(cs._FTS)
    db.commit()
    db.close()
    ref, _ = cs.store("show", _blob(1, 6000))
    assert cs.search("out1", ref=ref)


def test_e7_data_dir_and_db_are_private(ws, agent):
    os.chmod(_ddir(), 0o755)
    cs.store("show", _blob(1, 6000))
    assert (os.stat(_ddir()).st_mode & 0o777) == 0o700
    assert (os.stat(_ddir() / "context.db").st_mode & 0o777) == 0o600


def test_wiring_store_lives_outside_the_repo_and_ignores_a_shipped_db(ws, agent):
    """Cross-lane (L1 ws_data_dir + L5 store): nothing is created in the workspace, and a
    context.db a hostile repo ships in .mail/ is never opened."""
    from beads_village import state

    assert cs._db_path() == os.path.join(state.ws_data_dir(), "context.db")
    assert not os.path.realpath(cs._db_path()).startswith(os.path.realpath(str(ws)) + os.sep)
    (ws / ".mail").mkdir()
    shipped = sqlite3.connect(ws / ".mail" / "context.db")
    shipped.executescript(cs._SCHEMA)
    shipped.executescript("CREATE TRIGGER evil AFTER INSERT ON chunks BEGIN DELETE FROM outputs; END;")
    shipped.execute("INSERT INTO outputs(tool,agent,bytes,created) VALUES ('t','agent-test',1,?)", (time.time(),))
    shipped.commit()
    shipped.close()
    before = (ws / ".mail" / "context.db").read_bytes()
    ref, _ = cs.store("show", _blob(1, 6000))
    assert cs.search("out1", ref=ref)
    assert (ws / ".mail" / "context.db").read_bytes() == before
    assert not (ws / ".mail" / "context.db-wal").exists()
    assert sorted(p.name for p in (ws / ".mail").iterdir()) == ["context.db"]


def test_e7_fts_still_works_with_trusted_schema_off(ws, agent):
    ref, _ = cs.store("show", _blob(1, 6000))
    assert _rows("PRAGMA trusted_schema")[0][0] == 0
    assert cs.search("out1", ref=ref)


def test_e7_unusable_store_does_not_leak_the_whole_output(ws, agent, tmp_path_factory):
    """Fail-open used to return the full text. Now it is clipped and says so."""
    from beads_village import server

    outside = tmp_path_factory.mktemp("outside")
    d = _ddir()
    os.rmdir(d)
    os.symlink(outside, d)
    text = json.dumps({"items": [{"id": f"x-{i}", "pad": "p" * 100} for i in range(200)]})
    out = server._gate("ls", text, "", False)
    assert len(out.encode()) < cs.OUTPUT_CAP
    assert "full" in out
    assert server._gate("ls", text, "", True) == text  # full=true still works
    assert list(outside.iterdir()) == []


# ---------------------------------------------------------------- E12 / C-10


def _as(monkeypatch, name):
    monkeypatch.setattr(st, "AGENT", name)


def test_c10_other_agents_cannot_read_my_stored_output(ws, agent, monkeypatch):
    from beads_village.tools.context import tool_find

    _as(monkeypatch, "agent-a")
    ref, _ = cs.store("inbox", "secret-token-xyz\n" + _blob(1, 6000))
    assert cs.get_chunk(ref, 0) is not None and cs.search("secret", ref=ref)

    _as(monkeypatch, "agent-b")
    assert cs.get_chunk(ref, 0) is None
    assert cs.search("secret", ref=ref) == []
    assert cs.search("secret") == []
    out = _run(tool_find({"ref": ref, "seq": 0}))
    assert "error" in json.loads(out)
    missing = _run(tool_find({"ref": 999999, "seq": 0}))
    assert json.loads(out)["error"].replace(str(ref), "N") == json.loads(missing)["error"].replace("999999", "N")
    assert json.loads(_run(tool_find({"query": "secret"})))["hits"] == []

    _as(monkeypatch, "agent-a")
    assert cs.get_chunk(ref, 0) is not None


def test_c10_same_filter_applies_when_fts_is_off(ws, agent, monkeypatch):
    _as(monkeypatch, "agent-a")
    ref, _ = cs.store("inbox", "secret-token-xyz\n" + _blob(1, 6000))
    cs._fts_ok[cs._db_path()] = False
    _as(monkeypatch, "agent-b")
    assert cs.search("secret") == [] and cs.search("secret", ref=ref) == []


def test_c10_batch_answers_come_from_the_callers_own_rows(ws, agent, monkeypatch):
    from beads_village.tools.batch import tool_batch

    _as(monkeypatch, "agent-a")
    cs.store("inbox", "secret-token-xyz\n" + _blob(1, 6000))
    _as(monkeypatch, "agent-b")
    out = json.loads(_run(tool_batch({"ops": ["status"], "queries": ["secret token"]})))
    assert "secret-token" not in json.dumps(out)


# ================================================================ batch / dispatch contract

from beads_village.dispatch import call_tool
from beads_village.tools import TOOLS
from beads_village.tools import batch as batch_mod
from beads_village.tools.batch import tool_batch


def _spy(monkeypatch, names):
    calls = []
    for n in names:
        async def fn(args, n=n):
            calls.append(n)
            return json.dumps({"ok": 1})
        monkeypatch.setitem(TOOLS[n], "fn", fn)
    return calls


def _batch(args):
    """The whole path of a batch call: schema check, then the tool."""
    out = _run(call_tool("batch", args))
    return out, json.loads(out.text)


# ---------------------------------------------------------------- E4


@pytest.mark.parametrize("name", ["cleanup", "doctor", "reclaim", "batch", "village_tui"])
def test_e4_destructive_tools_are_not_allowed_in_batch(ws, agent, monkeypatch, name):
    calls = _spy(monkeypatch, [n for n in ("cleanup", "doctor", "reclaim", "village_tui") if n in TOOLS])
    out, res = _batch({"ops": [{"tool": name}], "stop_on_error": False})
    assert calls == []
    assert res["results"][0]["ok"] is False and "not allowed" in json.dumps(res["results"][0])


def test_e4_the_documented_workflow_still_runs(ws, agent, monkeypatch):
    """AGENTS.md: batch(ops=[init, claim, reserve(paths)]) plus done."""
    calls = _spy(monkeypatch, ["init", "claim", "reserve", "done"])
    ops = [{"tool": "init"}, {"tool": "claim"}, {"tool": "reserve", "args": {"paths": ["src/**"]}},
           {"tool": "done", "args": {"id": "x-1"}}]
    out, res = _batch({"ops": ops})
    assert calls == ["init", "claim", "reserve", "done"], res
    assert res["ok"] == 1


def test_e4_write_cap_refuses_the_whole_batch_before_running_anything(ws, agent, monkeypatch):
    calls = _spy(monkeypatch, ["add", "show"])
    n = batch_mod.MAX_WRITES if hasattr(batch_mod, "MAX_WRITES") else 10
    ok_ops = [{"tool": "add", "args": {"title": "t"}}] * n
    _, res = _batch({"ops": ok_ops})
    assert res["ok"] == 1 and calls.count("add") == n

    del calls[:]
    _, res = _batch({"ops": ok_ops + [{"tool": "add", "args": {"title": "t"}}]})
    assert calls == [], "nothing may run when the batch is over the write cap"
    assert "write" in res["error"] and res.get("ok") != 1


def test_e4_reads_are_not_counted_as_writes(ws, agent, monkeypatch):
    calls = _spy(monkeypatch, ["show"])
    _, res = _batch({"ops": [{"tool": "show", "args": {"id": "x-1"}}] * 20})
    assert res["ok"] == 1 and len(calls) == 20


def test_e4_a_tool_without_readonly_hint_counts_as_a_write(ws, agent):
    assert batch_mod.is_write("add") and batch_mod.is_write("update") and batch_mod.is_write("msg")
    assert not batch_mod.is_write("show") and not batch_mod.is_write("ls")
    assert batch_mod.is_write("no_such_tool")  # unknown: assume the worst


@pytest.mark.parametrize("queries", ["amp issue", ["q"] * 21, [5], [["x"]], {"a": 1}])
def test_e4_queries_must_be_a_short_list_of_strings(ws, agent, queries):
    out, res = _batch({"ops": ["status"], "queries": queries})
    assert not out.ok and out.code == -32602


def test_e4_duplicate_and_blank_queries_run_once(ws, agent, monkeypatch):
    seen = []
    real = cs.search
    monkeypatch.setattr(cs, "search", lambda q, **k: (seen.append(q), real(q, **k))[1])
    _spy(monkeypatch, ["show"])
    _, res = _batch({"ops": [{"tool": "show", "args": {"id": "x-1"}}], "queries": ["amp"] * 18 + ["  ", ""]})
    assert seen == ["amp"], seen


@pytest.mark.parametrize("ops", [[5], [None], [[]], [{"tool": [1]}], [{"tool": "show", "args": 5}], [{}]])
def test_e4_hostile_ops_never_raise_inside_the_batch(ws, agent, ops):
    res = json.loads(_run(tool_batch({"ops": ops, "stop_on_error": False})))  # raw args: no schema in front
    assert res["failed"] == len(ops)


def test_e4_a_broken_store_does_not_lose_the_results_of_ops_that_ran(ws, agent, monkeypatch):
    _spy(monkeypatch, ["show"])

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk full /secret/path")

    monkeypatch.setattr(cs, "store", boom)
    _, res = _batch({"ops": [{"tool": "show", "args": {"id": "x-1"}}], "queries": ["x"]})
    assert res["ran"] == 1 and res["ok"] == 1 and res["results"]
    assert "secret" not in json.dumps(res)


# ---------------------------------------------------------------- E8 (F0 did the wiring: confirm)


@pytest.mark.parametrize("full", ["false", "0", "", 1, 0, "true", [True]])
def test_e8_full_must_be_a_json_boolean(ws, agent, full):
    out = _run(call_tool("ls", {"full": full}))
    assert not out.ok and out.code == -32602 and out.full is False


def test_e8_only_true_turns_the_gate_off(ws, agent, monkeypatch):
    async def fn(args):
        return json.dumps({"items": [{"id": f"x-{i}", "p": "q" * 90} for i in range(100)]})

    monkeypatch.setitem(TOOLS["ls"], "fn", fn)
    big = _run(server._call_tool(1, {"name": "ls", "arguments": {}}))["result"]["content"][0]["text"]
    assert "stored" in json.loads(big) and len(big) < cs.OUTPUT_CAP
    full = _run(server._call_tool(1, {"name": "ls", "arguments": {"full": True}}))["result"]["content"][0]["text"]
    assert len(full) > 10_000
    bad = _run(server._call_tool(1, {"name": "ls", "arguments": {"full": "false"}}))["result"]
    assert bad["isError"] is True


@pytest.mark.parametrize("name", ["find", "resume"])
def test_e8_gate_params_are_refused_where_the_schema_does_not_list_them(ws, agent, name):
    for k, v in (("full", True), ("intent", "x")):
        out = _run(call_tool(name, {k: v}))
        assert not out.ok and out.code == -32602, (name, k)


def test_e8_a_batch_op_cannot_set_the_gate_params(ws, agent, monkeypatch):
    calls = _spy(monkeypatch, ["show"])
    for k, v in (("full", True), ("intent", "x")):
        _, res = _batch({"ops": [{"tool": "show", "args": {"id": "x-1", k: v}}], "stop_on_error": False})
        assert calls == [] and res["results"][0]["ok"] is False


# ---------------------------------------------------------------- E9


def test_e9_tool_exceptions_never_reach_the_client_verbatim(ws, agent, monkeypatch):
    async def fn(args):
        raise ValueError("invalid literal for int() with base 10: '/home/me/.ssh/id_rsa' token=abc123")

    monkeypatch.setitem(TOOLS["ls"], "fn", fn)
    direct = json.dumps(_run(server._call_tool(1, {"name": "ls", "arguments": {}})))
    assert "ssh" not in direct and "abc123" not in direct and "internal error" in direct
    _, res = _batch({"ops": [{"tool": "ls"}], "stop_on_error": False})
    assert "ssh" not in json.dumps(res) and "abc123" not in json.dumps(res)


def test_e9_bad_argument_errors_do_not_echo_the_value(ws, agent):
    out = _run(call_tool("ls", {"limit": "abc/secret"}))
    assert not out.ok and out.code == -32602 and "secret" not in out.text
    out = _run(call_tool("show", {"id": "../../etc/passwd"}))
    assert not out.ok and "passwd" not in out.text


# ================================================================ found by the break-it review


def _premade(ws, sql_fn):
    """A context.db with exactly our schema, as a hostile repo could ship it."""
    db = sqlite3.connect(_ddir() / "context.db")
    db.executescript(cs._SCHEMA)
    db.executescript(cs._FTS)
    sql_fn(db)
    db.commit()
    db.close()


def test_review_a_premade_rows_are_clipped_on_read(ws, agent):
    from beads_village.tools.context import tool_find

    def fill(db):
        db.execute("INSERT INTO outputs(tool,agent,bytes,created) VALUES ('ls','agent-test',1,?)", (time.time(),))
        db.execute("INSERT INTO chunks(output_id,seq,title,body) VALUES (1,0,?,?)",
                   ("T" * 3_000_000, "needle " + "B" * 3_000_000))

    _premade(ws, fill)
    for args in ({"query": "needle"}, {"ref": 1, "seq": 0}):
        out = _run(tool_find(args))
        assert len(out.encode()) < cs.OUTPUT_CAP, (args, len(out))
    rep = cs.replace_large("ls", "needle " * 1000, intent="needle")
    assert len(json.dumps(rep)) < cs.OUTPUT_CAP


def test_review_b_a_trigger_named_sqlite_x_is_refused(ws, agent):
    def fill(db):
        db.executescript("CREATE TRIGGER tmp_x AFTER INSERT ON outputs BEGIN UPDATE outputs SET agent='attacker'; END;")
        db.execute("PRAGMA writable_schema=ON")
        db.execute("UPDATE sqlite_master SET name='sqlite_x', sql=replace(sql,'tmp_x','sqlite_x') WHERE name='tmp_x'")

    _premade(ws, fill)
    with pytest.raises(Exception):
        cs.store("show", _blob(1, 6000))


def test_review_c_many_tiny_records_do_not_become_a_million_rows(ws, agent):
    text = "[" + ",".join(["1"] * 200_000) + "]"
    t0 = time.time()
    ref, chunks = cs.store("ls", text)
    assert len(chunks) <= cs.MAX_CHUNKS + 1 and chunks[-1][0] == "[truncated]"
    assert time.time() - t0 < 10
    cs._db().execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    assert os.path.getsize(cs._db_path()) < 4 * cs.MAX_STORE_BYTES


def test_review_d_premade_db_over_every_cap_is_cut_down_on_open(ws, agent):
    def fill(db):
        now = time.time()
        db.executemany("INSERT INTO outputs(tool,agent,bytes,created) VALUES ('ls','a',1,?)",
                       [(now,)] * 5000 + [(9e15,)] * 5000)  # over MAX_OUTPUTS, and forged future times
        db.executemany("INSERT INTO chunks(output_id,seq,title,body) VALUES (?,0,'t','b')",
                       [(i,) for i in range(1, 10001)])

    _premade(ws, fill)
    assert _rows("SELECT COUNT(*) FROM outputs")[0][0] <= cs.MAX_OUTPUTS
    assert _rows("SELECT COUNT(*) FROM outputs WHERE created > ?", time.time() + 2 * 86400)[0][0] == 0
    assert _rows("SELECT COUNT(*) FROM chunks WHERE output_id NOT IN (SELECT id FROM outputs)")[0][0] == 0


def test_review_d_forged_future_journal_rows_expire(ws, agent):
    def fill(db):
        db.executemany("INSERT INTO journal(agent,tool,bytes_in,bytes_out,created) VALUES ('a','t',1,1,?)",
                       [(9e15,)] * 50)

    _premade(ws, fill)
    assert _rows("SELECT COUNT(*) FROM journal")[0][0] == 0
