import asyncio
import json
import os
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

import pytest

from beads_village.tools.reservations import (
    try_atomic_reserve,
    _regions_overlap,
    _check_conflict,
    get_active_reservations,
    cleanup_expired_reservations,
)
from beads_village.helpers import path_hash


@pytest.fixture
def res_dir(tmp_path):
    d = str(tmp_path / "reservations")
    os.makedirs(d)
    # Also create a mail dir + db for auto-notifications
    mail = str(tmp_path / "mail")
    os.makedirs(mail, exist_ok=True)
    mail_db = os.path.join(mail, "mail.db")
    with patch("beads_village.tools.reservations.reservation_dir", return_value=d), \
         patch("beads_village.tools.reservations.mail_db_path", return_value=mail_db), \
         patch("beads_village.tools.reservations.mail_dir", return_value=mail):
        yield d


@pytest.fixture(autouse=True)
def _close_dbs():
    yield
    from beads_village.messaging import close_all_dbs
    close_all_dbs()


def _make_reservation(agent="agent-test", path="src/foo.py", ttl_seconds=600,
                      mode="exclusive", region=""):
    now = datetime.now()
    return {
        "path": path,
        "agent": agent,
        "reason": "testing",
        "mode": mode,
        "region": region,
        "created": now.isoformat(),
        "expires": (now + timedelta(seconds=ttl_seconds)).isoformat(),
    }


# --- Basic reservation tests (exclusive, backward compat) ---

class TestExclusiveReservations:
    def test_new_reservation_succeeds(self, res_dir):
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res = _make_reservation(agent="agent-A")
            success, existing = try_atomic_reserve("src/foo.py", res)

        assert success is True
        assert existing is None

        res_file = os.path.join(res_dir, f"{path_hash('src/foo.py')}.json")
        assert os.path.exists(res_file)
        with open(res_file) as f:
            stored = json.load(f)
        assert stored["agent"] == "agent-A"
        assert stored["mode"] == "exclusive"

    def test_conflict_different_agent(self, res_dir):
        res_file = os.path.join(res_dir, f"{path_hash('src/foo.py')}.json")
        existing_res = _make_reservation(agent="agent-B")
        with open(res_file, "w") as f:
            json.dump(existing_res, f)

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res = _make_reservation(agent="agent-A")
            success, existing = try_atomic_reserve("src/foo.py", res)

        assert success is False
        assert existing is not None
        assert existing["agent"] == "agent-B"

    def test_expired_overwrite(self, res_dir):
        res_file = os.path.join(res_dir, f"{path_hash('src/foo.py')}.json")
        expired_res = _make_reservation(agent="agent-B", ttl_seconds=-100)
        with open(res_file, "w") as f:
            json.dump(expired_res, f)

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res = _make_reservation(agent="agent-A")
            success, existing = try_atomic_reserve("src/foo.py", res)

        assert success is True

        with open(res_file) as f:
            stored = json.load(f)
        assert stored["agent"] == "agent-A"

    def test_same_agent_refresh(self, res_dir):
        res_file = os.path.join(res_dir, f"{path_hash('src/foo.py')}.json")
        original = _make_reservation(agent="agent-A", ttl_seconds=100)
        with open(res_file, "w") as f:
            json.dump(original, f)

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            new_res = _make_reservation(agent="agent-A", ttl_seconds=600)
            success, existing = try_atomic_reserve("src/foo.py", new_res)

        assert success is True


# --- Shared reservation tests ---

class TestSharedReservations:
    def test_shared_different_regions_succeeds(self, res_dir):
        """Two agents with shared mode and different regions should both succeed."""
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res_a = _make_reservation(
                agent="agent-A", mode="shared", region="function parse_args"
            )
            success_a, _ = try_atomic_reserve("src/foo.py", res_a)
        assert success_a is True

        with patch("beads_village.tools.reservations.AGENT", "agent-B"):
            res_b = _make_reservation(
                agent="agent-B", mode="shared", region="function validate_input"
            )
            success_b, _ = try_atomic_reserve("src/foo.py", res_b)
        assert success_b is True

    def test_shared_overlapping_regions_fails(self, res_dir):
        """Two agents with shared mode but overlapping regions should conflict."""
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res_a = _make_reservation(
                agent="agent-A", mode="shared", region="lines 50-120"
            )
            success_a, _ = try_atomic_reserve("src/foo.py", res_a)
        assert success_a is True

        with patch("beads_village.tools.reservations.AGENT", "agent-B"):
            res_b = _make_reservation(
                agent="agent-B", mode="shared", region="lines 100-200"
            )
            success_b, conflict = try_atomic_reserve("src/foo.py", res_b)
        assert success_b is False
        assert conflict is not None

    def test_shared_no_regions_succeeds(self, res_dir):
        """Two agents with shared mode and no regions should succeed (optimistic)."""
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res_a = _make_reservation(agent="agent-A", mode="shared")
            success_a, _ = try_atomic_reserve("src/foo.py", res_a)
        assert success_a is True

        with patch("beads_village.tools.reservations.AGENT", "agent-B"):
            res_b = _make_reservation(agent="agent-B", mode="shared")
            success_b, _ = try_atomic_reserve("src/foo.py", res_b)
        assert success_b is True

    def test_exclusive_blocks_shared(self, res_dir):
        """Exclusive lock should block shared requests."""
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res_a = _make_reservation(agent="agent-A", mode="exclusive")
            success_a, _ = try_atomic_reserve("src/foo.py", res_a)
        assert success_a is True

        with patch("beads_village.tools.reservations.AGENT", "agent-B"):
            res_b = _make_reservation(agent="agent-B", mode="shared", region="function foo")
            success_b, conflict = try_atomic_reserve("src/foo.py", res_b)
        assert success_b is False
        assert conflict is not None

    def test_shared_blocks_exclusive(self, res_dir):
        """Shared lock should block exclusive requests from other agents."""
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            res_a = _make_reservation(agent="agent-A", mode="shared")
            success_a, _ = try_atomic_reserve("src/foo.py", res_a)
        assert success_a is True

        with patch("beads_village.tools.reservations.AGENT", "agent-B"):
            res_b = _make_reservation(agent="agent-B", mode="exclusive")
            success_b, conflict = try_atomic_reserve("src/foo.py", res_b)
        assert success_b is False


# --- Region overlap detection ---

class TestRegionOverlap:
    def test_line_ranges_overlap(self):
        assert _regions_overlap("lines 50-120", "lines 100-200") is True

    def test_line_ranges_no_overlap(self):
        assert _regions_overlap("lines 50-99", "lines 100-200") is False

    def test_function_names_overlap(self):
        assert _regions_overlap("function parse_args", "function parse_args") is True

    def test_function_names_different(self):
        assert _regions_overlap("function parse_args", "function validate_input") is False

    def test_empty_regions_no_overlap(self):
        assert _regions_overlap("", "") is False

    def test_one_empty_region(self):
        assert _regions_overlap("function foo", "") is False


# --- Conflict check ---

class TestConflictCheck:
    def test_no_conflict_empty(self, res_dir):
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            result = _check_conflict("src/foo.py", "agent-A", "exclusive", "")
        assert result is None

    def test_conflict_exclusive_vs_exclusive(self, res_dir):
        # Place existing lock
        h = path_hash("src/foo.py")
        res_file = os.path.join(res_dir, f"{h}.json")
        existing = _make_reservation(agent="agent-B", mode="exclusive")
        with open(res_file, "w") as f:
            json.dump(existing, f)

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            result = _check_conflict("src/foo.py", "agent-A", "exclusive", "")
        assert result is not None
        assert result["agent"] == "agent-B"


# --- Cleanup with TTL expiry notifications ---

class TestCleanupExpired:
    def test_cleanup_removes_expired(self, res_dir):
        h = path_hash("src/foo.py")
        res_file = os.path.join(res_dir, f"{h}.json")
        expired = _make_reservation(agent="agent-A", ttl_seconds=-100)
        with open(res_file, "w") as f:
            json.dump(expired, f)

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            cleaned = cleanup_expired_reservations()
        assert cleaned == 1
        assert not os.path.exists(res_file)

    def test_active_reservations_excludes_expired(self, res_dir):
        h1 = path_hash("src/a.py")
        h2 = path_hash("src/b.py")

        # One active, one expired
        with open(os.path.join(res_dir, f"{h1}.json"), "w") as f:
            json.dump(_make_reservation(agent="a1", path="src/a.py", ttl_seconds=600), f)
        with open(os.path.join(res_dir, f"{h2}.json"), "w") as f:
            json.dump(_make_reservation(agent="a2", path="src/b.py", ttl_seconds=-100), f)

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            active = get_active_reservations()
        assert len(active) == 1
        assert active[0]["path"] == "src/a.py"


# --- Tool-level tests ---

class TestToolReserve:
    def test_tool_reserve_with_mode_and_region(self, res_dir):
        from beads_village.tools.reservations import tool_reserve
        from beads_village.state import S

        with patch("beads_village.tools.reservations.AGENT", "agent-A"), \
             patch("beads_village.tools.reservations.normalize_path", side_effect=lambda p: p):
            S.reserved_files = set()
            result = json.loads(asyncio.run(tool_reserve({
                "paths": ["src/foo.py"],
                "mode": "shared",
                "region": "function parse_args",
            })))

        assert result["granted"] == ["src/foo.py"]
        assert result["conflicts"] == []

    def test_tool_reserve_invalid_mode(self, res_dir):
        from beads_village.tools.reservations import tool_reserve

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            result = json.loads(asyncio.run(tool_reserve({
                "paths": ["src/foo.py"],
                "mode": "invalid",
            })))
        assert "error" in result


class TestToolReservations:
    def test_tool_reservations_shows_mode_region(self, res_dir):
        from beads_village.tools.reservations import tool_reservations

        h = path_hash("src/foo.py")
        res = _make_reservation(agent="agent-A", mode="shared", region="function foo")
        with open(os.path.join(res_dir, f"{h}_{path_hash('agent-A')}.json"), "w") as f:
            json.dump(res, f)

        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            result = json.loads(asyncio.run(tool_reservations({})))
        assert len(result) == 1
        assert result[0]["mode"] == "shared"
        assert result[0]["region"] == "function foo"


class TestGlobReservations:
    def test_glob_blocks_file_inside(self, res_dir):
        with patch("beads_village.tools.reservations.AGENT", "agent-A"):
            ok, _ = try_atomic_reserve("src/auth/**", _make_reservation(agent="agent-A", path="src/auth/**"))
            assert ok
        with patch("beads_village.tools.reservations.AGENT", "agent-B"):
            ok, holder = try_atomic_reserve("src/auth/login.py", _make_reservation(agent="agent-B", path="src/auth/login.py"))
            assert not ok
            assert holder["agent"] == "agent-A"

    def test_disjoint_globs_both_granted(self, res_dir):
        ok1, _ = try_atomic_reserve("src/auth/**", _make_reservation(agent="agent-A", path="src/auth/**"))
        ok2, _ = try_atomic_reserve("src/api/**", _make_reservation(agent="agent-B", path="src/api/**"))
        assert ok1 and ok2

    def test_directory_blocks_child(self, res_dir):
        ok1, _ = try_atomic_reserve("src", _make_reservation(agent="agent-A", path="src"))
        ok2, _ = try_atomic_reserve("src/a.py", _make_reservation(agent="agent-B", path="src/a.py"))
        assert ok1 and not ok2
