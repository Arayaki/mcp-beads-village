import json
import os
from unittest.mock import patch, AsyncMock

import pytest

from beads_village.tools.hive_bridge import (
    is_hive_active,
    tool_hive_lock,
    tool_hive_unlock,
    tool_hive_status_bridge,
)
from beads_village import state as st
from beads_village.tools import hive_bridge as _hb


@pytest.fixture(autouse=True)
def reset_state(tmp_path):
    original_ws = st.WS
    original_team = st.TEAM
    original_base = st.BEADS_VILLAGE_BASE
    st.WS = str(tmp_path)
    new_state = st.State()
    st.S = new_state
    _hb.S = new_state
    st.TEAM = "test-team"
    st.BEADS_VILLAGE_BASE = str(tmp_path / "village")
    os.makedirs(os.path.join(str(tmp_path), ".reservations"), exist_ok=True)
    yield
    st.WS = original_ws
    st.TEAM = original_team
    st.BEADS_VILLAGE_BASE = original_base
    old_state = st.State()
    st.S = old_state
    _hb.S = old_state


class TestIsHiveActive:
    def test_true_when_hive_dir_exists(self, tmp_path):
        hive_dir = tmp_path / ".hive"
        hive_dir.mkdir()
        assert is_hive_active(str(tmp_path)) is True

    def test_false_when_no_hive_dir(self, tmp_path):
        assert is_hive_active(str(tmp_path)) is False

    def test_false_when_hive_is_file_not_dir(self, tmp_path):
        (tmp_path / ".hive").write_text("not a dir")
        assert is_hive_active(str(tmp_path)) is False

    def test_false_for_nonexistent_path(self):
        assert is_hive_active("/nonexistent/path/xyz") is False


class TestToolHiveLock:
    @pytest.mark.asyncio
    async def test_reserves_files_with_hive_reason(self, tmp_path):
        with patch(
            "beads_village.tools.hive_bridge.tool_reserve",
            new_callable=AsyncMock,
            return_value=json.dumps(
                {
                    "granted": ["src/foo.py"],
                    "conflicts": [],
                    "expires": "2099-01-01T00:00:00",
                }
            ),
        ) as mock_reserve:
            result_json = await tool_hive_lock(
                {"paths": ["src/foo.py"], "task": "my-task"}
            )
            result = json.loads(result_json)
            assert result["granted"] == ["src/foo.py"]
            call_args = mock_reserve.call_args[0][0]
            assert "hive:" in call_args["reason"]
            assert "my-task" in call_args["reason"]

    @pytest.mark.asyncio
    async def test_error_without_paths(self):
        result_json = await tool_hive_lock({})
        result = json.loads(result_json)
        assert "error" in result

    @pytest.mark.asyncio
    async def test_default_ttl(self, tmp_path):
        with patch(
            "beads_village.tools.hive_bridge.tool_reserve",
            new_callable=AsyncMock,
            return_value=json.dumps(
                {"granted": ["a.py"], "conflicts": [], "expires": "2099-01-01T00:00:00"}
            ),
        ) as mock_reserve:
            await tool_hive_lock({"paths": ["a.py"]})
            call_args = mock_reserve.call_args[0][0]
            assert call_args["ttl"] == 900


class TestToolHiveUnlock:
    @pytest.mark.asyncio
    async def test_releases_hive_reservations(self, tmp_path):
        with patch(
            "beads_village.tools.hive_bridge.get_active_reservations",
            return_value=[
                {
                    "path": "src/a.py",
                    "agent": "agent-1",
                    "reason": "hive:task-1",
                    "expires": "2099-01-01T00:00:00",
                },
                {
                    "path": "src/b.py",
                    "agent": "agent-1",
                    "reason": "editing",
                    "expires": "2099-01-01T00:00:00",
                },
                {
                    "path": "src/c.py",
                    "agent": "agent-1",
                    "reason": "hive:task-2",
                    "expires": "2099-01-01T00:00:00",
                },
            ],
        ):
            with patch(
                "beads_village.tools.hive_bridge.tool_release",
                new_callable=AsyncMock,
                return_value=json.dumps({"released": ["src/a.py", "src/c.py"]}),
            ) as mock_release:
                result_json = await tool_hive_unlock({})
                result = json.loads(result_json)
                assert result["released"] == ["src/a.py", "src/c.py"]
                call_args = mock_release.call_args[0][0]
                paths = call_args["paths"]
                assert "src/a.py" in paths
                assert "src/c.py" in paths
                assert "src/b.py" not in paths

    @pytest.mark.asyncio
    async def test_unlock_no_hive_reservations(self, tmp_path):
        with patch(
            "beads_village.tools.hive_bridge.get_active_reservations",
            return_value=[
                {
                    "path": "src/b.py",
                    "agent": "agent-1",
                    "reason": "editing",
                    "expires": "2099-01-01T00:00:00",
                },
            ],
        ):
            result_json = await tool_hive_unlock({})
            result = json.loads(result_json)
            assert result["released"] == []


class TestToolHiveStatusBridge:
    @pytest.mark.asyncio
    async def test_returns_hive_and_beads_info(self, tmp_path):
        hive_dir = tmp_path / ".hive"
        hive_dir.mkdir()
        (hive_dir / "features").mkdir()

        with patch(
            "beads_village.tools.hive_bridge.tool_status",
            new_callable=AsyncMock,
            return_value=json.dumps(
                {"agent": "agent-1", "ws": str(tmp_path), "open": 3}
            ),
        ):
            result_json = await tool_hive_status_bridge({})
            result = json.loads(result_json)
            assert result["hive"]["active"] is True
            assert "beads" in result
            assert result["beads"]["agent"] == "agent-1"

    @pytest.mark.asyncio
    async def test_hive_inactive(self, tmp_path):
        with patch(
            "beads_village.tools.hive_bridge.tool_status",
            new_callable=AsyncMock,
            return_value=json.dumps(
                {"agent": "agent-1", "ws": str(tmp_path), "open": 0}
            ),
        ):
            result_json = await tool_hive_status_bridge({})
            result = json.loads(result_json)
            assert result["hive"]["active"] is False
            assert "beads" in result

    @pytest.mark.asyncio
    async def test_includes_hive_features(self, tmp_path):
        hive_dir = tmp_path / ".hive"
        hive_dir.mkdir()
        features_dir = hive_dir / "features"
        features_dir.mkdir()
        (features_dir / "feature-a").mkdir()
        (features_dir / "feature-b").mkdir()

        with patch(
            "beads_village.tools.hive_bridge.tool_status",
            new_callable=AsyncMock,
            return_value=json.dumps(
                {"agent": "agent-1", "ws": str(tmp_path), "open": 0}
            ),
        ):
            result_json = await tool_hive_status_bridge({})
            result = json.loads(result_json)
            assert sorted(result["hive"]["features"]) == ["feature-a", "feature-b"]


class TestToolRegistration:
    def test_bridge_tools_registered_when_hive_active(self, tmp_path):
        hive_dir = tmp_path / ".hive"
        hive_dir.mkdir()
        from beads_village.tools.hive_bridge import get_bridge_tools

        tools = get_bridge_tools(str(tmp_path))
        assert len(tools) == 3
        assert "hive_lock" in tools
        assert "hive_unlock" in tools
        assert "hive_status_bridge" in tools

    def test_bridge_tools_hidden_when_no_hive(self, tmp_path):
        from beads_village.tools.hive_bridge import get_bridge_tools

        tools = get_bridge_tools(str(tmp_path))
        assert len(tools) == 0

    def test_core_tools_count(self):
        from beads_village.tools import TOOLS

        assert len(TOOLS) >= 21
