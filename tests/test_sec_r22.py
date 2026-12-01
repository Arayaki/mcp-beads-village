"""R22: reverify-r21 P3-4, P3-5, P3-7, P3-9 (code and packaging; P3-1..3, 6, 8 are text)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from beads_village.tools import issues as issues_tools
from beads_village.tools import lifecycle as lc
from beads_village.tools import maintenance as mt

from .test_sec_r6 import claimed, needs_br, run  # noqa: F401
from .test_sec_r8 import held, tamper  # noqa: F401
from .test_sec_r18 import call, make_held, refused  # noqa: F401

REPO = str(Path(__file__).resolve().parent.parent)


@needs_br
class TestNotOwnerCodeIsSentEverywhere:
    def test_r22_update_done_assign_answer_not_owner(self, claimed, agent, monkeypatch):  # noqa: F811
        ws, mine, _ = claimed
        monkeypatch.setattr(issues_tools.S, "is_leader", True)
        u = json.loads(run(issues_tools.tool_update({"id": mine, "note": "x"})))
        d = json.loads(run(lc.tool_done({"id": mine, "msg": "x"})))
        a = json.loads(run(issues_tools.tool_assign({"id": mine, "role": "fe"})))
        for out in (u, d, a):
            assert out.get("code") == "NOT_OWNER" and "claimed by another agent" in out["error"], out


class TestAgentAllStopsTheServer:
    def test_r22_beads_agent_all_is_refused_at_start(self, tmp_path):
        e = {k: v for k, v in os.environ.items() if k != "BEADS_AGENT"}
        e.update(BEADS_AGENT="all", PYTHONPATH=REPO)
        out = subprocess.run([sys.executable, "-c", "import beads_village.state"], env=e, capture_output=True,
                             text=True, cwd=str(tmp_path))
        assert out.returncode != 0 and "BEADS_AGENT" in out.stderr and "Traceback" not in out.stderr


@needs_br
class TestHistoryFileHint:
    def test_r22_a_bad_history_file_names_the_history_file(self, br_ws, agent):
        h, _ = make_held(br_ws, 2)
        tamper(br_ws, h, assignee="agent-new")
        (br_ws / ".beads" / "issues.history.jsonl").write_bytes(b"not json at all\n")
        out = call(mt.tool_sync)
        assert "issues.history.jsonl" in json.dumps(out), out


class TestLicense:
    def test_r22_mit_license_with_the_holder(self):
        text = (Path(REPO) / "LICENSE").read_text()
        assert text.startswith("MIT License") and "Copyright (c) 2025-2026 Arayaki" in text
        assert 'THE SOFTWARE IS PROVIDED "AS IS"' in text

    def test_r22_pyproject_ships_it(self):
        assert "LICENSE" in (Path(REPO) / "pyproject.toml").read_text()
