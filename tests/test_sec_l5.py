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


def test_e5_memory_stays_flat_for_a_huge_line():
    if not sys.platform.startswith("linux"):
        pytest.skip("ru_maxrss in KiB is Linux only")
    import resource  # noqa: F401  (Linux only)

    with tempfile.TemporaryDirectory(prefix="bv-l5-") as root:
        root = os.path.realpath(root)
        p = subprocess.Popen(
            [sys.executable, "-m", "beads_village.server"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            cwd=root, env=_env(root),
        )
        import threading

        def feed():
            try:
                chunk = b"a" * (1 << 20)
                p.stdin.write(b'{"jsonrpc":"2.0","id":1,"method":"ping","x":"')
                for _ in range(96):  # 96 MiB, 12x the cap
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
        assert [json.loads(x).get("id") for x in out.splitlines()] == [None, 2]
        # Before the fix this was ~1.1 GB per 100 MB. 120 MB leaves room for the interpreter.
        assert ru.ru_maxrss / 1024 < 120, f"{ru.ru_maxrss / 1024:.0f} MB"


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
