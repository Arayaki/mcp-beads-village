import json
import os
import pytest
from unittest.mock import patch, AsyncMock

from beads_village.tools.lifecycle import tool_init, tool_claim, tool_done
from beads_village import state as st
from beads_village.tools import lifecycle as _lc


@pytest.fixture(autouse=True)
def reset_state(tmp_path, monkeypatch):
    # init(ws=) may only move inside the startup workspace: make tmp_path that.
    monkeypatch.setenv("BEADS_WS", str(tmp_path))
    original_ws = st.WS
    original_team = st.TEAM
    original_agent = st.AGENT
    original_base = st.BEADS_VILLAGE_BASE
    st.WS = str(tmp_path)
    new_state = st.State()
    st.S = new_state
    _lc.S = new_state
    st.TEAM = "test-team"
    st.BEADS_VILLAGE_BASE = str(tmp_path / "village")
    yield
    st.WS = original_ws
    st.TEAM = original_team
    st.AGENT = original_agent
    st.BEADS_VILLAGE_BASE = original_base
    old_state = st.State()
    st.S = old_state
    _lc.S = old_state


@pytest.mark.asyncio
async def test_init_creates_directories(tmp_path):
    with patch(
        "beads_village.tools.lifecycle.br",
        new_callable=AsyncMock,
        return_value={"ok": 1},
    ):
        with patch("beads_village.tools.lifecycle.register_agent", return_value={}):
            with patch(
                "beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock
            ):
                with patch("beads_village.tools.lifecycle.get_registry") as mock_reg:
                    mock_reg.return_value.register = lambda *a, **k: None
                    result_json = await tool_init({"ws": str(tmp_path)})
                    result = json.loads(result_json)
                    assert result["ok"] == 1
                    assert os.path.isdir(os.path.join(str(tmp_path), ".mail"))
                    assert os.path.isdir(os.path.join(str(tmp_path), ".reservations"))


@pytest.mark.asyncio
async def test_claim_no_tasks_returns_hint():
    mock_backend = type("MockBackend", (), {"do_sync": lambda self: {"ok": 1}})()
    with patch(
        "beads_village.tools.lifecycle._get_backend",
        return_value=mock_backend,
    ):
        with patch(
            "beads_village.tools.lifecycle.br",
            new_callable=AsyncMock,
            return_value=[],
        ):
            result_json = await tool_claim({})
            result = json.loads(result_json)
            assert result["ok"] == 0
            assert "no ready tasks" in result["msg"]
            assert "hint" in result


@pytest.mark.asyncio
async def test_done_clears_state_and_increments():
    st.S.issue = "bd-99"
    st.S.reserved_files = {"src/a.py", "src/b.py"}
    st.S.done = 2
    mock_backend = type("MockBackend", (), {"do_sync": lambda self: {"ok": 1}})()
    # `done` reads the issue first (owner + updated_at), then closes it.
    shown = [{"id": "bd-99", "status": "in_progress", "updated_at": "2026-01-01T00:00:00Z"}]

    async def fake_br(*args, **kw):
        return shown if args[0] == "show" else {"ok": 1}

    with patch(
        "beads_village.tools.lifecycle._get_backend",
        return_value=mock_backend,
    ):
        with patch(
            "beads_village.tools.lifecycle.br",
            new=fake_br,
        ):
            with patch(
                "beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock
            ):
                with patch("beads_village.tools.lifecycle.get_registry") as mock_reg:
                    mock_reg.return_value.update_task = lambda *a, **k: None
                    result_json = await tool_done({"id": "bd-99", "msg": "completed"})
                    result = json.loads(result_json)
                    assert result["ok"] == 1
                    assert result["done"] == 3
                    assert st.S.issue is None
                    assert len(st.S.reserved_files) == 0


@pytest.mark.asyncio
async def test_init_does_not_auto_launch_tui_even_if_requested(tmp_path):
    with patch(
        "beads_village.tools.lifecycle.br",
        new_callable=AsyncMock,
        return_value={"ok": 1},
    ):
        with patch("beads_village.tools.lifecycle.register_agent", return_value={}):
            with patch(
                "beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock
            ):
                with patch("beads_village.tools.lifecycle.get_registry") as mock_reg:
                    mock_reg.return_value.register = lambda *a, **k: None
                    result_json = await tool_init(
                        {"ws": str(tmp_path), "leader": True, "start_tui": True}
                    )
                    result = json.loads(result_json)
                    assert result["ok"] == 1
                    assert result["is_leader"] is True
                    assert result["tui_started"] is False


def _init_patches(br_mock):
    return [
        patch("beads_village.tools.lifecycle.br", br_mock),
        patch("beads_village.tools.lifecycle.register_agent", return_value={}),
        patch("beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock),
        patch("beads_village.tools.lifecycle.get_registry"),
    ]


async def _run_init(tmp_path, br_mock):
    ps = _init_patches(br_mock)
    for p in ps:
        p.start()
    try:
        return json.loads(await tool_init({"ws": str(tmp_path)}))
    finally:
        for p in ps:
            p.stop()


@pytest.mark.asyncio
async def test_init_is_plain_the_backend_pins_the_db(tmp_path):
    """The `--db` pin lives in BeadsBackend.build_cmd (test_sec_r6.py): init passes no flag."""
    br_mock = AsyncMock(return_value={"ok": 1})
    await _run_init(tmp_path, br_mock)
    args = br_mock.await_args.args
    assert args[0] == "init"
    assert args == ("init",)


@pytest.mark.asyncio
async def test_init_existing_local_beads_uses_plain_init(tmp_path):
    os.makedirs(tmp_path / ".beads")
    br_mock = AsyncMock(return_value={"ok": 1})
    await _run_init(tmp_path, br_mock)
    assert br_mock.await_args.args == ("init",)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "err",
    [
        "ALREADY_INITIALIZED: Already initialized at './.beads/beads.db'",
        "This workspace is already initialized.",
    ],
)
async def test_init_accepts_already_initialized(tmp_path, err):
    result = await _run_init(tmp_path, AsyncMock(return_value={"error": err}))
    assert result.get("ok") == 1


@pytest.mark.asyncio
async def test_init_reports_unrelated_error_containing_already(tmp_path):
    err = "SYNC_CONFLICT: automatic WAL index recovery already failed"
    result = await _run_init(tmp_path, AsyncMock(return_value={"error": err}))
    assert "error" in result
    assert "SYNC_CONFLICT" in result["error"]


@pytest.mark.asyncio
async def test_claim_filters_by_role_using_labels():
    issues = [
        {"id": "x-1", "title": "be work", "priority": 1, "labels": ["be"]},
        {"id": "x-2", "title": "fe work", "priority": 2, "labels": ["fe"]},
    ]

    async def fake_br(*args, **kw):
        return issues if args and args[0] == "ready" else {"ok": 1}

    _lc.S.role = "fe"
    mock_backend = type("MockBackend", (), {"do_sync": lambda self: {"ok": 1}})()
    with patch("beads_village.tools.lifecycle._get_backend", return_value=mock_backend), \
         patch("beads_village.tools.lifecycle.br", side_effect=fake_br), \
         patch("beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock), \
         patch("beads_village.tools.lifecycle.get_registry"):
        result = json.loads(await tool_claim({}))
    assert result["id"] == "x-2"
    assert result["tags"] == ["fe"]


def _claim_patches(fake):
    return [
        patch("beads_village.tools.lifecycle.br", side_effect=fake),
        patch("beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock),
        patch("beads_village.tools.lifecycle.get_registry"),
    ]


async def _run_claim(fake):
    ps = _claim_patches(fake)
    for p in ps:
        p.start()
    try:
        return json.loads(await tool_claim({}))
    finally:
        for p in ps:
            p.stop()


def _sched(*issues):
    return {
        "recommendations": [
            {"rank": n + 1, "score": 50 - n, "issue": i} for n, i in enumerate(issues)
        ]
    }


@pytest.mark.asyncio
async def test_claim_uses_scheduler_rank_and_atomic_claim():
    calls = []

    async def fake(*args, **kw):
        calls.append(args)
        if args[0] == "scheduler":
            return _sched({"id": "x-2", "title": "best"}, {"id": "x-1", "title": "next"})
        return [{"id": args[1], "status": "in_progress"}]

    _lc.S.role = None
    result = await _run_claim(fake)
    assert result["id"] == "x-2"
    assert result["score"] == 50
    assert ("update", "x-2", "--claim") in calls
    assert not any(c[0] == "ready" for c in calls)


@pytest.mark.asyncio
async def test_claim_skips_lost_race():
    async def fake(*args, **kw):
        if args[0] == "scheduler":
            return _sched({"id": "x-1", "title": "taken"}, {"id": "x-2", "title": "free"})
        if args[1] == "x-1":
            return {"error": "CLAIM_CONFLICT: already assigned", "code": "CLAIM_CONFLICT"}
        return [{"id": "x-2"}]

    _lc.S.role = None
    result = await _run_claim(fake)
    assert result["id"] == "x-2"


@pytest.mark.asyncio
async def test_claim_all_lost():
    async def fake(*args, **kw):
        if args[0] == "scheduler":
            return _sched({"id": "x-1", "title": "a"})
        return {"error": "CLAIM_CONFLICT: taken", "code": "CLAIM_CONFLICT"}

    _lc.S.role = None
    result = await _run_claim(fake)
    assert result["ok"] == 0
    assert result["lost"] == ["x-1"]


@pytest.mark.asyncio
async def test_claim_skips_assigned_and_falls_back_to_ready():
    async def fake(*args, **kw):
        if args[0] == "scheduler":
            return {"error": "unknown command"}
        if args[0] == "ready":
            assert args[1:] == ("--unassigned",)
            return [{"id": "x-9", "title": "fallback"}]
        return [{"id": "x-9"}]

    _lc.S.role = None
    result = await _run_claim(fake)
    assert result["id"] == "x-9"
