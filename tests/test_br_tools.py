"""Tests for extra br tools."""

import json
import pytest
from unittest.mock import patch, MagicMock

from beads_village.tools.br_tools import (
    tool_search,
    tool_stale,
    tool_changelog,
    tool_graph,
    tool_defer,
    tool_undefer,
    _require_br,
)


class TestRequireBr:
    """_require_br() gate function."""

    def test_returns_none_when_br(self):
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            assert _require_br() is None

    def test_returns_error_when_no_cli(self):
        with patch(
            "beads_village.tools.br_tools.require_br",
            side_effect=FileNotFoundError("br CLI not found"),
        ):
            result = json.loads(_require_br())
            assert "error" in result
            assert "br CLI not found" in result["error"]


class TestSearch:
    @pytest.mark.asyncio
    async def test_search_requires_query(self):
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            result = json.loads(await tool_search({}))
            assert result["error"] == "query required"

    @pytest.mark.asyncio
    async def test_search_calls_br(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = [{"id": "br-1", "title": "Match"}]
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                result = json.loads(await tool_search({"query": "auth", "limit": 5}))
        mock_backend.run.assert_called_once_with("search", "auth", "--limit", "5")
        assert result[0]["id"] == "br-1"

class TestStale:
    @pytest.mark.asyncio
    async def test_stale_default(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = []
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                result = json.loads(await tool_stale({}))
        mock_backend.run.assert_called_once_with("stale")

    @pytest.mark.asyncio
    async def test_stale_with_days(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = [{"id": "br-5"}]
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                await tool_stale({"days": 7})
        mock_backend.run.assert_called_once_with("stale", "--days", "7")


class TestChangelog:
    @pytest.mark.asyncio
    async def test_changelog_basic(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = {"changelog": "..."}
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                result = json.loads(await tool_changelog({}))
        mock_backend.run.assert_called_once_with("changelog")

    @pytest.mark.asyncio
    async def test_changelog_with_since_tag(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = {"ok": 1}
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                await tool_changelog({"since_tag": "v1.0"})
        mock_backend.run.assert_called_once_with("changelog", "--since-tag", "v1.0")


class TestGraph:
    @pytest.mark.asyncio
    async def test_graph_all(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = {"output": "digraph..."}
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                await tool_graph({"all": True, "compact": True})
        mock_backend.run.assert_called_once_with("graph", "--compact", "--all")

    @pytest.mark.asyncio
    async def test_graph_single_issue(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = {"output": "..."}
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                await tool_graph({"issue": "br-10"})
        mock_backend.run.assert_called_once_with("graph", "br-10")


class TestDefer:
    @pytest.mark.asyncio
    async def test_defer_requires_ids(self):
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            result = json.loads(await tool_defer({}))
            assert "ids required" in result["error"]

    @pytest.mark.asyncio
    async def test_defer_with_until(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = {"ok": 1}
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                await tool_defer({"ids": ["br-1", "br-2"], "until": "2026-04-01"})
        mock_backend.run.assert_called_once_with(
            "defer", "br-1", "br-2", "--until", "2026-04-01"
        )


class TestUndefer:
    @pytest.mark.asyncio
    async def test_undefer_requires_ids(self):
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            result = json.loads(await tool_undefer({}))
            assert "ids required" in result["error"]

    @pytest.mark.asyncio
    async def test_undefer_calls_br(self):
        mock_backend = MagicMock()
        mock_backend.run.return_value = {"ok": 1}
        with patch("beads_village.tools.br_tools.require_br", return_value="/usr/bin/br"):
            with patch(
                "beads_village.tools.br_tools._get_backend", return_value=mock_backend
            ):
                await tool_undefer({"ids": ["br-3"]})
        mock_backend.run.assert_called_once_with("undefer", "br-3")
