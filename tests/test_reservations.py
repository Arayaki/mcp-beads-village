import json
import os
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from beads_village.tools.reservations import try_atomic_reserve
from beads_village.helpers import path_hash


@pytest.fixture
def res_dir(tmp_path):
    d = str(tmp_path / "reservations")
    os.makedirs(d)
    with patch("beads_village.tools.reservations.reservation_dir", return_value=d):
        yield d


def _make_reservation(agent="agent-test", path="src/foo.py", ttl_seconds=600):
    now = datetime.now()
    return {
        "path": path,
        "agent": agent,
        "reason": "testing",
        "created": now.isoformat(),
        "expires": (now + timedelta(seconds=ttl_seconds)).isoformat(),
    }


def test_new_reservation_succeeds(res_dir):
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


def test_conflict_different_agent(res_dir):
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


def test_expired_overwrite(res_dir):
    res_file = os.path.join(res_dir, f"{path_hash('src/foo.py')}.json")
    expired_res = _make_reservation(agent="agent-B", ttl_seconds=-100)
    with open(res_file, "w") as f:
        json.dump(expired_res, f)

    with patch("beads_village.tools.reservations.AGENT", "agent-A"):
        res = _make_reservation(agent="agent-A")
        success, existing = try_atomic_reserve("src/foo.py", res)

    assert success is True
    assert existing is None

    with open(res_file) as f:
        stored = json.load(f)
    assert stored["agent"] == "agent-A"


def test_same_agent_refresh(res_dir):
    res_file = os.path.join(res_dir, f"{path_hash('src/foo.py')}.json")
    original = _make_reservation(agent="agent-A", ttl_seconds=100)
    with open(res_file, "w") as f:
        json.dump(original, f)

    with patch("beads_village.tools.reservations.AGENT", "agent-A"):
        new_res = _make_reservation(agent="agent-A", ttl_seconds=600)
        success, existing = try_atomic_reserve("src/foo.py", new_res)

    assert success is True
    assert existing is None

    with open(res_file) as f:
        stored = json.load(f)
    assert stored["agent"] == "agent-A"
