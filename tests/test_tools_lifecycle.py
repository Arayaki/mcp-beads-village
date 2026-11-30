import json
import os
import pytest
from unittest.mock import patch, AsyncMock

from beads_village.tools.lifecycle import tool_init, tool_claim, tool_done
from beads_village import state as st
from beads_village.tools import lifecycle as _lc


@pytest.fixture(autouse=True)
def reset_state(tmp_path):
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
        "beads_village.tools.lifecycle.bd",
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
            "beads_village.tools.lifecycle.bd",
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
    with patch(
        "beads_village.tools.lifecycle._get_backend",
        return_value=mock_backend,
    ):
        with patch(
            "beads_village.tools.lifecycle.bd",
            new_callable=AsyncMock,
            return_value={"ok": 1},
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
        "beads_village.tools.lifecycle.bd",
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


class _FakeBackend:
    def __init__(self, binary):
        self.binary = binary
        self.working_dir = st.WS


def _init_patches(bd_mock, binary="br"):
    return [
        patch("beads_village.tools.lifecycle.bd", bd_mock),
        patch(
            "beads_village.tools.lifecycle._get_backend",
            return_value=_FakeBackend(binary),
        ),
        patch("beads_village.tools.lifecycle.register_agent", return_value={}),
        patch("beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock),
        patch("beads_village.tools.lifecycle.get_registry"),
    ]


async def _run_init(tmp_path, bd_mock, binary="br"):
    ps = _init_patches(bd_mock, binary)
    for p in ps:
        p.start()
    try:
        return json.loads(await tool_init({"ws": str(tmp_path)}))
    finally:
        for p in ps:
            p.stop()


@pytest.mark.asyncio
async def test_init_br_pins_db_to_workspace(tmp_path):
    bd_mock = AsyncMock(return_value={"ok": 1})
    await _run_init(tmp_path, bd_mock, "br")
    args = bd_mock.await_args.args
    assert args[0] == "init"
    assert args[1:] == ("--db", os.path.join(str(tmp_path), ".beads", "beads.db"))


@pytest.mark.asyncio
async def test_init_br_existing_local_beads_uses_plain_init(tmp_path):
    os.makedirs(tmp_path / ".beads")
    bd_mock = AsyncMock(return_value={"ok": 1})
    await _run_init(tmp_path, bd_mock, "br")
    assert bd_mock.await_args.args == ("init",)


@pytest.mark.asyncio
async def test_init_bd_uses_plain_init(tmp_path):
    bd_mock = AsyncMock(return_value={"ok": 1})
    await _run_init(tmp_path, bd_mock, "bd")
    assert bd_mock.await_args.args == ("init",)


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

    async def fake_bd(*args, **kw):
        return issues if args and args[0] == "ready" else {"ok": 1}

    _lc.S.role = "fe"
    mock_backend = type("MockBackend", (), {"do_sync": lambda self: {"ok": 1}})()
    with patch("beads_village.tools.lifecycle._get_backend", return_value=mock_backend), \
         patch("beads_village.tools.lifecycle.bd", side_effect=fake_bd), \
         patch("beads_village.tools.lifecycle.send_msg", new_callable=AsyncMock), \
         patch("beads_village.tools.lifecycle.get_registry"):
        result = json.loads(await tool_claim({}))
    assert result["id"] == "x-2"
    assert result["tags"] == ["fe"]
