from beads_village.state import State


def test_state_defaults():
    s = State()
    assert s.issue is None
    assert s.done == 0
    assert len(s.reserved_files) == 0
    assert s.role is None
    assert s.is_leader is False


def test_state_reserved_files_is_set():
    s = State()
    s.reserved_files.add("a.py")
    s.reserved_files.add("b.py")
    assert "a.py" in s.reserved_files
    assert len(s.reserved_files) == 2
