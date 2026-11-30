"""beads_village.safety: one test group per function, hostile inputs included."""

import json
import os
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from beads_village import safety as sf
from beads_village.safety import (
    ArgError, LockTimeout, NotOwner, SafetyError, UnsafePath,
)

POSIX = os.name == "posix"
needs_posix = pytest.mark.skipif(not POSIX, reason="POSIX permissions/symlinks/FIFOs")

HOSTILE_NAMES = [
    "", " ", "..", ".", "../x", "x/..", "/abs/x", "a/b", "a\\b", "a\x00b", ".hidden",
    "-x", "--db=/x", "a..b", "a b", "a\nb", "ok\n", "x" * 65, "ça", "a:b",
    None, 5, 1.5, True, ["a"], {"a": 1}, ("a",), b"abc",
]


def _msg_has_no_value(exc, value):
    assert isinstance(exc, SafetyError)
    if isinstance(value, str) and len(value) > 2:
        assert value not in str(exc)


# ------------------------------------------------------------ names and ids

@pytest.mark.parametrize("ok", ["default", "a", "team-1", "my.team_2", "A" * 64, "x1"])
def test_validate_team_accepts(ok):
    assert sf.validate_team(ok) == ok


@pytest.mark.parametrize("bad", HOSTILE_NAMES)
def test_validate_team_rejects(bad):
    with pytest.raises(ArgError) as e:
        sf.validate_team(bad)
    _msg_has_no_value(e.value, bad)


@pytest.mark.parametrize("ok", ["agent-123", "claude@host", "a+b", "fe.1", "A" * 64])
def test_validate_agent_accepts(ok):
    assert sf.validate_agent(ok) == ok


@pytest.mark.parametrize("bad", HOSTILE_NAMES)
def test_validate_agent_rejects(bad):
    with pytest.raises(ArgError):
        sf.validate_agent(bad)


@pytest.mark.parametrize("ok", ["br-42", "br-42.1", "mcp-beads-village-x1y", "a", "7"])
def test_validate_issue_id_accepts(ok):
    assert sf.validate_issue_id(ok) == ok


@pytest.mark.parametrize("bad", HOSTILE_NAMES + ["br-1\n", "-h", "--actor", "br 1", "br/1"])
def test_validate_issue_id_rejects(bad):
    with pytest.raises(ArgError):
        sf.validate_issue_id(bad)


# ------------------------------------------------------------ argv

def test_argv_arg_accepts_plain_values():
    assert sf.argv_arg("2026-01-01") == "2026-01-01"
    assert sf.argv_arg("a b c") == "a b c"


@pytest.mark.parametrize("bad", [
    "", "-", "--", "-h", "--db=/etc/x", "--actor", "-1", "a\x00", "x" * 2000,
    None, 5, ["a"], {"a": 1}, b"a",
])
def test_argv_arg_rejects(bad):
    with pytest.raises(ArgError):
        sf.argv_arg(bad)


def test_argv_arg_max_len_is_configurable():
    assert sf.argv_arg("x" * 5, max_len=5)
    with pytest.raises(ArgError):
        sf.argv_arg("x" * 6, max_len=5)


def test_argv_ids_valid_list():
    assert sf.argv_ids(["br-1", "br-2.1"]) == ["br-1", "br-2.1"]


@pytest.mark.parametrize("bad", [
    "br-1",                       # a string must NOT be split per character
    [], (), None, 5, {"a": 1},
    ["--db=/x"], ["br-1", "--actor", "evil"], ["br-1", ""], ["br-1", None], ["br-1", ["br-2"]],
    ["br-1", {"a": 1}], ["br-1\n"], ["br-1"] * 51,
])
def test_argv_ids_rejects(bad):
    with pytest.raises(ArgError):
        sf.argv_ids(bad)


def test_argv_ids_cap_is_50():
    assert len(sf.argv_ids(["br-1"] * 50)) == 50


# ------------------------------------------------------------ typed args

def test_req_str():
    assert sf.req_str({"k": "v"}, "k") == "v"
    for bad in [{}, {"k": None}, {"k": ""}, {"k": 5}, {"k": ["v"]}, {"k": {"a": 1}},
                {"k": "a\x00b"}, {"k": "\ud800"}, {"k": "x" * 11}, {"k": True}]:
        with pytest.raises(ArgError):
            sf.req_str(bad, "k", max=10)
    assert sf.req_str({"k": ""}, "k", min=0) == ""


def test_opt_str():
    assert sf.opt_str({}, "k") is None
    assert sf.opt_str({"k": None}, "k", "d") == "d"
    assert sf.opt_str({"k": ""}, "k") == ""
    for bad in [{"k": 5}, {"k": ["a"]}, {"k": "a\x00"}, {"k": "x" * 11}, {"k": "\udcff\ud800"}]:
        with pytest.raises(ArgError):
            sf.opt_str(bad, "k", max=10)


@pytest.mark.parametrize("v,expected", [(5, 5), ("10", 10), ("-3", -3), ("+7", 7), (5.0, 5), (0, 0)])
def test_opt_int_accepts(v, expected):
    assert sf.opt_int({"n": v}, "n", -10, 100) == expected


@pytest.mark.parametrize("v", [
    True, False, "abc", "1e3", " 5", "5 ", "", "0x10", "5.0", "٣",  # arabic-indic digit
    5.5, float("nan"), float("inf"), -float("inf"), [5], {"a": 1}, "9" * 40, 10**30, 2**53 + 1,
    "1\n", b"5",
])
def test_opt_int_rejects_bad_types(v):
    with pytest.raises(ArgError):
        sf.opt_int({"n": v}, "n", -(10**20), 10**20)


def test_opt_int_range_and_default_and_none():
    assert sf.opt_int({}, "n", 1, 5, default=3) == 3
    assert sf.opt_int({"n": None}, "n", 1, 5) is None
    for v in (0, 6, "6", -1):
        with pytest.raises(ArgError):
            sf.opt_int({"n": v}, "n", 1, 5)  # error, never a silent clamp


def test_opt_bool_is_strict():
    assert sf.opt_bool({"b": True}, "b") is True
    assert sf.opt_bool({"b": False}, "b", True) is False
    assert sf.opt_bool({}, "b") is False
    assert sf.opt_bool({"b": None}, "b", True) is True
    for bad in ["false", "true", "False", 0, 1, "", [], {}, "no"]:
        with pytest.raises(ArgError):
            sf.opt_bool({"b": bad}, "b")


def test_opt_str_list():
    assert sf.opt_str_list({}, "l") == []
    assert sf.opt_str_list({"l": None}, "l") == []
    assert sf.opt_str_list({"l": ["a", "b"]}, "l") == ["a", "b"]
    for bad in ["abc", ("a",), {"a": 1}, [5], [None], [["a"]], [{"a": 1}], ["a\x00"], ["x" * 11],
                ["a"] * 4, 5]:
        with pytest.raises(ArgError):
            sf.opt_str_list({"l": bad}, "l", max_items=3, max_len=10)


def test_as_int_matches_opt_int():
    assert sf.as_int("12", "n") == 12
    with pytest.raises(ArgError):
        sf.as_int(None, "n")


def test_check_text_rejects_lone_surrogate_that_would_crash_encode():
    with pytest.raises(ArgError):
        sf.check_text("a\ud800b", "k", 100)
    assert sf.check_text("ok ✓", "k", 100) == "ok ✓"


# ------------------------------------------------------------ resolve_ws / ws_roots

def test_ws_roots_reads_env_without_touching_os_environ(tmp_path):
    a, b = str(tmp_path / "a"), str(tmp_path / "b")
    roots, any_ = sf.ws_roots("/start", {"BEADS_ALLOWED_WS": os.pathsep.join([a, "", b])})
    assert roots == ["/start", a, b] and any_ is False
    roots, any_ = sf.ws_roots("/start", {"BEADS_ALLOW_ANY_WS": "1"})
    assert roots == ["/start"] and any_ is True
    assert sf.ws_roots("/s", {"BEADS_ALLOW_ANY_WS": "yes"})[1] is False


def test_resolve_ws_inside_root(tmp_path):
    root = tmp_path / "ws"
    (root / "sub").mkdir(parents=True)
    assert sf.resolve_ws(str(root), [str(root)]) == os.path.realpath(root)
    assert sf.resolve_ws(str(root / "sub"), [str(root)]) == os.path.realpath(root / "sub")
    assert sf.resolve_ws(str(root / "sub" / ".." / "sub"), [str(root)]) == os.path.realpath(root / "sub")


def test_resolve_ws_rejects_escapes_and_does_not_mutate(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (tmp_path / "ws-evil").mkdir()  # shares the string prefix "ws"
    outside = tmp_path / "other"
    outside.mkdir()
    before = sorted(os.listdir(tmp_path))
    for bad in [str(outside), str(tmp_path / "ws-evil"), str(root / ".." / "other"),
                "/", "/etc", str(root / "nope"), str(root / "a" / "b" / "c"), str(tmp_path)]:
        with pytest.raises(ArgError):
            sf.resolve_ws(bad, [str(root)])
    assert sorted(os.listdir(tmp_path)) == before  # nothing created


@needs_posix
def test_resolve_ws_symlink_out_of_root_is_refused(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    outside = tmp_path / "other"
    outside.mkdir()
    (root / "link").symlink_to(outside)
    with pytest.raises(ArgError):
        sf.resolve_ws(str(root / "link"), [str(root)])
    # and a symlink INTO the root from outside is fine (it resolves inside)
    (tmp_path / "alias").symlink_to(root)
    assert sf.resolve_ws(str(tmp_path / "alias"), [str(root)]) == os.path.realpath(root)


@pytest.mark.parametrize("bad", [None, "", 5, ["x"], {"a": 1}, "a\x00b", "x" * 5000, b"/tmp"])
def test_resolve_ws_rejects_bad_types(bad, tmp_path):
    with pytest.raises(ArgError):
        sf.resolve_ws(bad, [str(tmp_path)])
    with pytest.raises(ArgError):
        sf.resolve_ws(bad, [str(tmp_path)], allow_any=True)


def test_resolve_ws_file_is_not_a_workspace(tmp_path):
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(ArgError):
        sf.resolve_ws(str(f), [str(tmp_path)])


def test_resolve_ws_allow_any_and_junk_roots(tmp_path):
    other = tmp_path / "o"
    other.mkdir()
    assert sf.resolve_ws(str(other), [], allow_any=True) == os.path.realpath(other)
    with pytest.raises(ArgError):
        sf.resolve_ws(str(other), [], allow_any=False)
    with pytest.raises(ArgError):
        sf.resolve_ws(str(other), [None, "", 5])  # junk roots never match


def test_resolve_ws_relative_path_uses_cwd(tmp_path, monkeypatch):
    (tmp_path / "w").mkdir()
    monkeypatch.chdir(tmp_path)
    assert sf.resolve_ws("w", [str(tmp_path)]) == os.path.realpath(tmp_path / "w")


# ------------------------------------------------------------ private_dir

@needs_posix
def test_private_dir_creates_0700_and_parents(tmp_path):
    p = str(tmp_path / "a" / "b" / ".mail")
    assert sf.private_dir(p, under=str(tmp_path)) == p
    for d in (tmp_path / "a", tmp_path / "a" / "b", tmp_path / "a" / "b" / ".mail"):
        assert stat.S_IMODE(d.stat().st_mode) == 0o700


@needs_posix
def test_private_dir_tightens_existing_loose_dir(tmp_path):
    d = tmp_path / "mail"
    d.mkdir(mode=0o755)
    os.chmod(d, 0o755)
    sf.private_dir(str(d), under=str(tmp_path))
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    sf.private_dir(str(d), under=str(tmp_path))  # idempotent


@needs_posix
def test_private_dir_refuses_symlink_final_and_leaves_target_alone(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir(mode=0o755)
    os.chmod(victim, 0o755)
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / ".mail").symlink_to(victim)
    with pytest.raises(UnsafePath):
        sf.private_dir(str(tmp_path / "ws" / ".mail"), under=str(tmp_path / "ws"))
    assert stat.S_IMODE(victim.stat().st_mode) == 0o755  # not chmod'ed through the link
    assert os.listdir(victim) == []


@needs_posix
def test_private_dir_refuses_symlink_in_the_middle(tmp_path):
    victim = tmp_path / "victim"
    victim.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "team").symlink_to(victim)
    with pytest.raises(UnsafePath):
        sf.private_dir(str(ws / "team" / "mail"), under=str(ws))
    assert os.listdir(victim) == []  # nothing created through the link


@needs_posix
def test_private_dir_refuses_dangling_symlink_and_regular_file(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "dangling").symlink_to(tmp_path / "does-not-exist")
    with pytest.raises(UnsafePath):
        sf.private_dir(str(ws / "dangling"), under=str(ws))
    assert not (tmp_path / "does-not-exist").exists()
    (ws / "file").write_text("x")
    with pytest.raises(UnsafePath):
        sf.private_dir(str(ws / "file"), under=str(ws))


def test_private_dir_refuses_paths_outside_under(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    for bad in [str(tmp_path / "other"), str(ws / ".." / "other"), str(tmp_path), "/etc", str(ws) + "-evil"]:
        with pytest.raises(UnsafePath):
            sf.private_dir(bad, under=str(ws))
    assert not (tmp_path / "other").exists()


@needs_posix
def test_private_dir_under_may_be_a_symlink(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    (tmp_path / "alias").symlink_to(real)
    sf.private_dir(str(tmp_path / "alias" / ".mail"), under=str(tmp_path / "alias"))
    assert (real / ".mail").is_dir()


def test_private_dir_under_itself_is_ok_and_not_chmoded(tmp_path):
    os.chmod(tmp_path, 0o755)
    assert sf.private_dir(str(tmp_path), under=str(tmp_path)) == str(tmp_path)
    if POSIX:
        assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o755


# ------------------------------------------------------------ open_private

def _read_fd(fd):
    with os.fdopen(fd, "rb") as f:
        return f.read()


@needs_posix
def test_open_private_creates_0600_and_roundtrips(tmp_path):
    p = str(tmp_path / "f")
    fd = sf.open_private(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    os.write(fd, b"hi")
    os.close(fd)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert _read_fd(sf.open_private(p, os.O_RDONLY)) == b"hi"


@needs_posix
def test_open_private_refuses_symlink_even_dangling_and_does_not_create_target(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("S")
    (tmp_path / "ln").symlink_to(secret)
    (tmp_path / "dangling").symlink_to(tmp_path / "created-through-link")
    with pytest.raises(UnsafePath):
        sf.open_private(str(tmp_path / "ln"), os.O_RDONLY)
    with pytest.raises(UnsafePath):
        sf.open_private(str(tmp_path / "ln"), os.O_WRONLY | os.O_TRUNC)
    assert secret.read_text() == "S"
    with pytest.raises(UnsafePath):
        sf.open_private(str(tmp_path / "dangling"), os.O_WRONLY | os.O_CREAT)
    assert not (tmp_path / "created-through-link").exists()


@needs_posix
def test_open_private_refuses_fifo_without_hanging(tmp_path):
    p = str(tmp_path / "fifo")
    os.mkfifo(p)
    t0 = time.monotonic()
    with pytest.raises(UnsafePath):
        sf.open_private(p, os.O_RDONLY)
    assert time.monotonic() - t0 < 2


@needs_posix
def test_open_private_truncates_only_our_regular_files(tmp_path):
    p = tmp_path / "f"
    p.write_text("old data")
    os.close(sf.open_private(str(p), os.O_WRONLY | os.O_TRUNC))
    assert p.read_text() == ""
    victim = tmp_path / "victim"
    victim.write_text("keep me")
    (tmp_path / "ln").symlink_to(victim)
    with pytest.raises(UnsafePath):
        sf.open_private(str(tmp_path / "ln"), os.O_WRONLY | os.O_TRUNC)
    assert victim.read_text() == "keep me"
    os.mkfifo(tmp_path / "fifo")
    with pytest.raises((UnsafePath, OSError)):
        sf.open_private(str(tmp_path / "fifo"), os.O_RDWR | os.O_TRUNC)


@needs_posix
def test_open_private_refuses_directory_and_device(tmp_path):
    with pytest.raises(UnsafePath):
        sf.open_private(str(tmp_path), os.O_RDONLY)
    with pytest.raises(UnsafePath):
        sf.open_private("/dev/null", os.O_RDONLY)


@needs_posix
def test_open_private_tightens_loose_existing_file(tmp_path):
    p = tmp_path / "f"
    p.write_text("x")
    os.chmod(p, 0o644)
    os.close(sf.open_private(str(p), os.O_RDONLY))
    assert stat.S_IMODE(p.stat().st_mode) == 0o600
    os.chmod(p, 0o400)
    os.close(sf.open_private(str(p), os.O_RDONLY))
    assert stat.S_IMODE(p.stat().st_mode) == 0o400  # never loosened


def test_open_private_missing_file_is_a_plain_oserror(tmp_path):
    with pytest.raises(FileNotFoundError):
        sf.open_private(str(tmp_path / "nope"), os.O_RDONLY)


# ------------------------------------------------------------ write_atomic

@needs_posix
def test_write_atomic_writes_bytes_and_str_with_0600(tmp_path):
    p = str(tmp_path / "f.json")
    sf.write_atomic(p, "héllo")
    assert open(p, "rb").read() == "héllo".encode()
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    sf.write_atomic(p, b"\x00\x01")
    assert open(p, "rb").read() == b"\x00\x01"
    assert os.listdir(tmp_path) == ["f.json"]  # no temp left


@needs_posix
def test_write_atomic_replaces_a_symlink_instead_of_following_it(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("V")
    (tmp_path / "t").symlink_to(victim)
    sf.write_atomic(str(tmp_path / "t"), "new")
    assert victim.read_text() == "V"
    assert not (tmp_path / "t").is_symlink() and (tmp_path / "t").read_text() == "new"


def test_write_atomic_failure_leaves_old_file_and_no_temp(tmp_path):
    d = tmp_path / "target"
    d.mkdir()  # os.replace(file -> directory) must fail
    with pytest.raises(OSError):
        sf.write_atomic(str(d), "x")
    assert os.listdir(tmp_path) == ["target"]
    p = tmp_path / "ok"
    p.write_text("old")
    with pytest.raises(TypeError):
        sf.write_atomic(str(p), 123)  # type: ignore[arg-type]
    assert p.read_text() == "old" and sorted(os.listdir(tmp_path)) == ["ok", "target"]


def test_write_atomic_concurrent_readers_never_see_partial(tmp_path):
    p = str(tmp_path / "f")
    sf.write_atomic(p, "A" * 100_000)
    stop, bad = threading.Event(), []

    def reader():
        while not stop.is_set():
            data = open(p, "rb").read()
            if data not in (b"A" * 100_000, b"B" * 100_000):
                bad.append(len(data))

    th = threading.Thread(target=reader)
    th.start()
    for i in range(60):
        sf.write_atomic(p, ("B" if i % 2 == 0 else "A") * 100_000)
    stop.set()
    th.join()
    assert bad == []


# ------------------------------------------------------------ file_lock

def test_file_lock_basic_and_reacquire(tmp_path):
    p = str(tmp_path / ".lock")
    with sf.file_lock(p, timeout=1):
        pass
    with sf.file_lock(p, timeout=1):
        pass
    assert os.path.exists(p)  # lock file is kept (deleting it races)


def test_file_lock_excludes_threads(tmp_path):
    p = str(tmp_path / ".lock")
    counter = {"n": 0, "max": 0, "cur": 0}

    def work():
        for _ in range(20):
            with sf.file_lock(p, timeout=10):
                counter["cur"] += 1
                counter["max"] = max(counter["max"], counter["cur"])
                time.sleep(0.001)
                counter["cur"] -= 1
                counter["n"] += 1

    ts = [threading.Thread(target=work) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert counter["n"] == 80 and counter["max"] == 1


def test_file_lock_times_out_when_another_process_holds_it(tmp_path):
    p = str(tmp_path / ".lock")
    code = (
        "import sys, time\n"
        "from beads_village.safety import file_lock\n"
        "with file_lock(sys.argv[1], timeout=5):\n"
        "    print('held', flush=True)\n"
        "    time.sleep(3)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code, p], stdout=subprocess.PIPE,
                            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        assert proc.stdout.readline().strip() == b"held"
        t0 = time.monotonic()
        with pytest.raises(LockTimeout):
            with sf.file_lock(p, timeout=0.3):
                pytest.fail("must not get the lock")
        elapsed = time.monotonic() - t0
        assert 0.25 <= elapsed < 2.0  # our deadline, not an OS cliff
    finally:
        proc.kill()
        proc.wait()
    with sf.file_lock(p, timeout=2):  # a killed holder frees it
        pass


def test_file_lock_released_when_body_raises(tmp_path):
    p = str(tmp_path / ".lock")
    with pytest.raises(RuntimeError):
        with sf.file_lock(p, timeout=1):
            raise RuntimeError("boom")
    with sf.file_lock(p, timeout=0.2):
        pass


@needs_posix
def test_file_lock_refuses_symlinked_lock_file(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("V")
    (tmp_path / ".lock").symlink_to(victim)
    with pytest.raises(UnsafePath):
        with sf.file_lock(str(tmp_path / ".lock"), timeout=1):
            pass
    assert victim.read_text() == "V"


# ------------------------------------------------------------ load_json_dict

def _w(tmp_path, data, name="f.json"):
    p = tmp_path / name
    p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return str(p)


def test_load_json_dict_ok(tmp_path):
    assert sf.load_json_dict(_w(tmp_path, '{"a": 1}')) == {"a": 1}


@pytest.mark.parametrize("body", [
    "", "   ", "{", "[1,2]", "5", "null", '"s"', "true", '{"a":',
    b"\xff\xfe{}", b"\x00", "{'a': 1}",
    "[" * 200_000, '{"a":' * 100_000, "[" * 200_000 + "]" * 200_000,
    "1" * 5000, '{"n": ' + "9" * 6000 + "}",
    '{"a": NaN}', '{"a": Infinity}', '{"a": -Infinity}',
])
def test_load_json_dict_returns_none_on_bad_content(tmp_path, body):
    assert sf.load_json_dict(_w(tmp_path, body)) is None


def test_load_json_dict_size_cap(tmp_path):
    big = json.dumps({"k": "x" * 5000})
    assert sf.load_json_dict(_w(tmp_path, big), max_bytes=1000) is None
    assert sf.load_json_dict(_w(tmp_path, big), max_bytes=10_000) == {"k": "x" * 5000}


def test_load_json_dict_missing_and_directory(tmp_path):
    assert sf.load_json_dict(str(tmp_path / "nope")) is None
    assert sf.load_json_dict(str(tmp_path)) is None


@needs_posix
def test_load_json_dict_symlink_fifo_device(tmp_path):
    real = _w(tmp_path, '{"a": 1}', "real.json")
    os.symlink(real, tmp_path / "ln.json")
    assert sf.load_json_dict(str(tmp_path / "ln.json")) is None
    os.mkfifo(tmp_path / "fifo.json")
    t0 = time.monotonic()
    assert sf.load_json_dict(str(tmp_path / "fifo.json")) is None
    assert time.monotonic() - t0 < 2
    assert sf.load_json_dict("/dev/zero") is None


@pytest.mark.parametrize("bad", [None, 5, ["x"], "a\x00b"])
def test_load_json_dict_never_raises_on_odd_paths(bad):
    assert sf.load_json_dict(bad) is None  # type: ignore[arg-type]


# ------------------------------------------------------------ parse_ts

NOW = datetime(2026, 11, 30, 12, 0, 0)


def test_parse_ts_naive_iso_is_returned_as_is():
    assert sf.parse_ts("2026-11-30T10:00:00") == datetime(2026, 11, 30, 10, 0, 0)
    assert sf.parse_ts("2026-11-30T10:00:00.123456") == datetime(2026, 11, 30, 10, 0, 0, 123456)


def test_parse_ts_tz_aware_is_converted_to_naive_local_and_comparable():
    aware = datetime(2026, 11, 30, 10, 0, 0, tzinfo=timezone.utc)
    expect = aware.astimezone().replace(tzinfo=None)
    for s in ("2026-11-30T10:00:00+00:00", "2026-11-30T10:00:00Z", "2026-11-30T17:00:00+07:00"):
        got = sf.parse_ts(s)
        assert got is not None and got.tzinfo is None and got == expect
    # the original crash: naive vs aware comparison
    assert sf.parse_ts("2099-01-01T00:00:00+00:00") > datetime.now()


def test_parse_ts_int_and_float_epoch():
    ref = datetime.fromtimestamp(1_700_000_000)
    assert sf.parse_ts(1_700_000_000) == ref
    assert sf.parse_ts(1_700_000_000.0) == ref
    assert sf.parse_ts(0) is not None


@pytest.mark.parametrize("bad", [
    None, True, False, "", " ", "junk", "2026-13-45", "2026-11-30T25:00:00", "x" * 100,
    10**30, -10**30, 1e300, float("nan"), float("inf"), [], {}, ["2026-11-30"], b"2026-11-30",
    "9999-12-31T23:59:59-23:59", "0001-01-01T00:00:00+23:59",
])
def test_parse_ts_junk_gives_none(bad):
    assert sf.parse_ts(bad) is None


def test_parse_ts_clamp_future_only_when_asked():
    future = (NOW + timedelta(days=3650)).isoformat()
    assert sf.parse_ts(future) > NOW
    assert sf.parse_ts(future, clamp_future=True, now=NOW) == NOW
    past = (NOW - timedelta(hours=1)).isoformat()
    assert sf.parse_ts(past, clamp_future=True, now=NOW) == NOW - timedelta(hours=1)
    assert sf.parse_ts(4_000_000_000, clamp_future=True, now=NOW) == NOW  # int in the future


# ------------------------------------------------------------ skip_bad

def test_skip_bad_drops_bad_entries_and_keeps_the_rest():
    def v(e):
        return {"path": e["path"], "n": int(e["n"])}

    entries = [{"path": "a", "n": 1}, "str", 5, None, [1, 2], {"path": "b"}, {"path": "c", "n": "x"},
               {"path": "d", "n": "4"}]
    assert sf.skip_bad(entries, v) == [{"path": "a", "n": 1}, {"path": "d", "n": 4}]


def test_skip_bad_mapping_uses_values_and_nonsequences_give_empty():
    assert sf.skip_bad({"x": 1, "y": 2}, lambda e: e * 2) == [2, 4]
    for bad in (None, 5, "abc", b"abc", object()):
        assert sf.skip_bad(bad, lambda e: e) == []


def test_skip_bad_none_result_drops_and_validator_errors_never_escape():
    def v(e):
        if e == "boom":
            raise RecursionError
        return None if e == "drop" else e

    assert sf.skip_bad(["a", "drop", "boom", "b"], v) == ["a", "b"]


# ------------------------------------------------------------ assert_owner

def test_assert_owner_allows_unassigned_and_self():
    for issue in ({"id": "x"}, {"id": "x", "assignee": None}, {"id": "x", "assignee": ""}, {"id": "x", "assignee": "me"}):
        assert sf.assert_owner(issue, "me") is None


@pytest.mark.parametrize("issue", [
    {"id": "x", "assignee": "other"}, {"id": "x", "assignee": "ME"}, {"id": "x", "assignee": "me "},
    {"id": "x", "assignee": 5}, {"id": "x", "assignee": ["me"]}, {"id": "x", "assignee": {"a": 1}},
    {"id": "x", "assignee": True},
    None, [], [{"id": "x", "assignee": "me"}], "me", 5,   # cannot verify: fail closed
    {}, {"error": "not found"}, {"assignee": "me"}, {"id": 5}, {"id": ["x"]},  # not a br issue record
])
def test_assert_owner_rejects(issue):
    with pytest.raises(NotOwner) as e:
        sf.assert_owner(issue, "me")
    assert "reclaim" in str(e.value) or "verify" in str(e.value)


# ------------------------------------------------------------ scrub

def test_scrub_passes_safety_errors_and_hides_everything_else():
    assert sf.scrub(ArgError("ttl must be 1-3600")) == "ttl must be 1-3600"
    assert sf.scrub(NotOwner("claimed by another agent")) == "claimed by another agent"
    for exc in (ValueError("/home/u/.ssh/id_rsa"), OSError(2, "No such file", "/etc/shadow"),
                RuntimeError("SELECT * FROM mail WHERE x='secret'"), KeyError("k"), RecursionError()):
        assert sf.scrub(exc) == "internal error"


def test_safety_error_messages_never_echo_the_bad_value():
    secret = "S3CR3T-<value>"
    for fn in (sf.validate_team, sf.validate_agent, sf.validate_issue_id, sf.argv_arg):
        with pytest.raises(SafetyError) as e:
            fn("-" + secret + "\x00")
        assert secret not in str(e.value)
    with pytest.raises(SafetyError) as e:
        sf.resolve_ws("/nonexistent/" + secret, [])
    assert secret not in str(e.value)
    with pytest.raises(SafetyError) as e:
        sf.opt_int({"n": secret}, "n", 0, 1)
    assert secret not in str(e.value)


def test_error_hierarchy():
    for cls in (ArgError, UnsafePath, NotOwner, LockTimeout):
        assert issubclass(cls, SafetyError)
    assert not issubclass(UnsafePath, ArgError)  # dispatch maps ArgError -> -32602 only


# ------------------------------------------------------------ findings from the adversarial review

def test_argv_arg_and_resolve_ws_reject_lone_surrogates(tmp_path):
    with pytest.raises(ArgError):
        sf.argv_arg("\ud800")
    with pytest.raises(ArgError):
        sf.resolve_ws("/tmp/\ud800", [str(tmp_path)])


@pytest.mark.parametrize("bad", ["a\x00b", "\ud800", "", None, 5, b"x"])
def test_file_helpers_raise_unsafepath_not_valueerror_for_bad_paths(tmp_path, bad):
    with pytest.raises(UnsafePath):
        sf.private_dir(bad, under=str(tmp_path))
    with pytest.raises(UnsafePath):
        sf.open_private(bad, os.O_RDONLY)
    with pytest.raises(UnsafePath):
        sf.write_atomic(bad, "x")


@needs_posix
def test_dotdot_cannot_hide_a_symlink_hop(tmp_path):
    other = tmp_path / "other" / "deep"
    other.mkdir(parents=True)
    u = tmp_path / "u"
    u.mkdir()
    (u / "lnk").symlink_to(other)
    with pytest.raises(UnsafePath):
        sf.private_dir(str(u / "lnk" / ".." / "x"), under=str(u))
    with pytest.raises(UnsafePath):
        sf.write_atomic(str(u / "lnk" / ".." / "wa"), "x")
    with pytest.raises(UnsafePath):
        sf.open_private(str(u / "lnk" / ".." / "f"), os.O_RDONLY)
    assert not (tmp_path / "other" / "x").exists() and not (tmp_path / "other" / "wa").exists()


@needs_posix
def test_private_dir_tightens_every_component_below_under(tmp_path):
    mid = tmp_path / "mid"
    mid.mkdir()
    os.chmod(mid, 0o777)
    sf.private_dir(str(mid / "leaf"), under=str(tmp_path))
    assert stat.S_IMODE(mid.stat().st_mode) == 0o700


@needs_posix
def test_open_private_refuses_hardlinked_files(tmp_path):
    a = tmp_path / "a"
    a.write_text("x")
    os.link(a, tmp_path / "b")
    with pytest.raises(UnsafePath):
        sf.open_private(str(tmp_path / "b"), os.O_RDONLY)


@pytest.mark.parametrize("body", ['{"a": 1e999}', '{"a": -1e999}', '{"a": "\\ud800"}', '{"\\ud800": 1}',
                                  '{"a": ["x", {"b": "\\udfff"}]}'])
def test_load_json_dict_rejects_inf_and_lone_surrogates(tmp_path, body):
    assert sf.load_json_dict(_w(tmp_path, body)) is None


def test_ws_roots_are_made_absolute(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    roots, _ = sf.ws_roots("rel-start", {"BEADS_ALLOWED_WS": "rel2" + os.pathsep + "a\x00b"})
    assert roots == [str(tmp_path / "rel-start"), str(tmp_path / "rel2")]


def test_parse_ts_rejects_negative_epoch_and_accepts_aware_now():
    assert sf.parse_ts(-1) is None and sf.parse_ts(-1.5) is None
    aware_now = datetime.now(timezone.utc)
    got = sf.parse_ts(4_000_000_000, clamp_future=True, now=aware_now)
    assert got is not None and got.tzinfo is None


@pytest.mark.parametrize("bad", [None, "5", float("nan"), -1, 601, True])
def test_file_lock_rejects_bad_timeouts(tmp_path, bad):
    with pytest.raises(ArgError):
        with sf.file_lock(str(tmp_path / ".l"), timeout=bad):
            pass
