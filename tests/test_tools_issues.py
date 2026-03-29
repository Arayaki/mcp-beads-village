import json
import pytest
from unittest.mock import patch, AsyncMock

from beads_village.tools.issues import tool_add, tool_ls, tool_show


@pytest.mark.asyncio
async def test_add_requires_title():
    result_json = await tool_add({})
    result = json.loads(result_json)
    assert "error" in result
    assert "title required" in result["error"]


@pytest.mark.asyncio
async def test_add_validates_priority():
    result_json = await tool_add({"title": "test", "pri": 99})
    result = json.loads(result_json)
    assert "error" in result
    assert "invalid priority" in result["error"]


@pytest.mark.asyncio
async def test_ls_returns_paginated():
    mock_issues = [
        {"id": "bd-1", "title": "Task 1", "priority": 1, "status": "open"},
        {"id": "bd-2", "title": "Task 2", "priority": 2, "status": "open"},
    ]
    with patch(
        "beads_village.tools.issues.bd",
        new_callable=AsyncMock,
        return_value=mock_issues,
    ):
        result_json = await tool_ls({"status": "open", "limit": 10})
        result = json.loads(result_json)
        assert "items" in result
        assert result["total"] == 2
        assert result["count"] == 2
        assert result["items"][0]["id"] == "bd-1"
