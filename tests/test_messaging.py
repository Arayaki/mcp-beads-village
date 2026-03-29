import asyncio
import json
import os
import tempfile
import time
from unittest import mock

import pytest


@pytest.fixture
def mail_env(tmp_path):
    ws = str(tmp_path / "workspace")
    os.makedirs(ws, exist_ok=True)
    mail = os.path.join(ws, ".mail")
    os.makedirs(mail, exist_ok=True)
    global_mail = str(tmp_path / "global_mail")
    os.makedirs(global_mail, exist_ok=True)

    patches = {
        "beads_village.state.WS": ws,
        "beads_village.state.AGENT": "agent-test",
        "beads_village.state.TEAM": "test-team",
        "beads_village.state.BEADS_VILLAGE_BASE": str(tmp_path / "village"),
    }
    with mock.patch.dict(os.environ, {}, clear=False):
        with mock.patch.multiple(
            "beads_village.state", **{k.split(".")[-1]: v for k, v in patches.items()}
        ):
            with mock.patch("beads_village.state.mail_dir", return_value=mail):
                with mock.patch(
                    "beads_village.state.global_mail_dir", return_value=global_mail
                ):
                    yield {
                        "ws": ws,
                        "mail": mail,
                        "global_mail": global_mail,
                        "tmp": tmp_path,
                    }


def _write_msg(directory, msg_dict, age_seconds=0):
    ts = time.time() - age_seconds
    fname = f"{ts:.6f}_{os.urandom(3).hex()}.json"
    path = os.path.join(directory, fname)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(msg_dict, f)
    return path


class TestBasicSendReceive:
    def test_basic_send_receive(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env = create_envelope(subject="test", sender="agent-test", to="all")
        d = envelope_to_dict(env)

        assert d["s"] == "test"
        assert d["f"] == "agent-test"
        assert d["t"] == "all"
        assert "ts" in d


class TestThreadId:
    def test_thread_id_defaults_and_custom(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env_default = create_envelope(subject="x", sender="a1", to="all")
        assert env_default.thread_id == ""

        env_custom = create_envelope(
            subject="x", sender="a1", to="all", thread_id="bd-42"
        )
        d = envelope_to_dict(env_custom)
        assert d["thread"] == "bd-42"


class TestCc:
    def test_cc_field_in_envelope(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env = create_envelope(subject="x", sender="a1", to="a2", cc=["a3", "a4"])
        d = envelope_to_dict(env)

        assert d["cc"] == ["a3", "a4"]

    def test_cc_defaults_empty(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env = create_envelope(subject="x", sender="a1", to="all")
        d = envelope_to_dict(env)

        assert d["cc"] == []


class TestAckRequired:
    def test_ack_required_field(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env = create_envelope(subject="x", sender="a1", to="a2", ack_required=True)
        d = envelope_to_dict(env)
        assert d["ack_required"] is True

    def test_ack_required_defaults_false(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env = create_envelope(subject="x", sender="a1", to="all")
        d = envelope_to_dict(env)
        assert d["ack_required"] is False


class TestInboxFilterByThread:
    def test_inbox_filter_by_thread(self, mail_env):
        from beads_village.tools.messaging import tool_inbox

        _write_msg(
            mail_env["mail"],
            {
                "f": "a1",
                "t": "all",
                "s": "msg1",
                "b": "",
                "ts": "2024-01-01T00:00:00",
                "thread": "bd-10",
                "imp": "normal",
                "ws": "",
            },
        )
        _write_msg(
            mail_env["mail"],
            {
                "f": "a2",
                "t": "all",
                "s": "msg2",
                "b": "",
                "ts": "2024-01-01T00:01:00",
                "thread": "bd-42",
                "imp": "normal",
                "ws": "",
            },
        )
        _write_msg(
            mail_env["mail"],
            {
                "f": "a3",
                "t": "all",
                "s": "msg3",
                "b": "",
                "ts": "2024-01-01T00:02:00",
                "thread": "bd-42",
                "imp": "normal",
                "ws": "",
            },
        )

        result = json.loads(asyncio.run(tool_inbox({"thread": "bd-42"})))

        subjects = [m["s"] for m in result]
        assert "msg2" in subjects
        assert "msg3" in subjects
        assert "msg1" not in subjects


class TestCleanupMessages:
    def test_cleanup_old_messages(self, mail_env):
        from beads_village.messaging import cleanup_messages

        _write_msg(
            mail_env["mail"],
            {"f": "a1", "t": "all", "s": "old", "b": ""},
            age_seconds=5 * 86400,
        )
        _write_msg(
            mail_env["mail"],
            {"f": "a1", "t": "all", "s": "new", "b": ""},
            age_seconds=0,
        )

        result = cleanup_messages(days=3, directory=mail_env["mail"])

        assert result["deleted"] >= 1
        remaining = [f for f in os.listdir(mail_env["mail"]) if f.endswith(".json")]
        assert len(remaining) == 1


class TestAutoCleanupOnInbox:
    def test_inbox_auto_cleans_old_messages(self, mail_env):
        """inbox() should auto-delete messages older than 7 days."""
        from beads_village.tools.messaging import tool_inbox

        # Write a 10-day-old message and a fresh one
        _write_msg(
            mail_env["mail"],
            {
                "f": "a1",
                "t": "all",
                "s": "ancient",
                "b": "",
                "ts": "2024-01-01",
                "thread": "",
                "imp": "normal",
                "ws": "",
            },
            age_seconds=10 * 86400,
        )
        _write_msg(
            mail_env["mail"],
            {
                "f": "a1",
                "t": "all",
                "s": "fresh",
                "b": "",
                "ts": "2024-06-01",
                "thread": "",
                "imp": "normal",
                "ws": "",
            },
            age_seconds=0,
        )

        json_files_before = [
            f for f in os.listdir(mail_env["mail"]) if f.endswith(".json")
        ]
        assert len(json_files_before) == 2

        # Reading inbox should auto-cleanup the old message
        asyncio.run(tool_inbox({"n": 10}))

        json_files_after = [
            f for f in os.listdir(mail_env["mail"]) if f.endswith(".json")
        ]
        assert len(json_files_after) == 1  # only the fresh one remains


class TestEnvelopeFields:
    def test_envelope_has_all_fields(self, mail_env):
        from beads_village.messaging import MessageEnvelope

        env = MessageEnvelope(
            sender="a1",
            to="a2",
            subject="test",
            body="hello",
            timestamp="2024-01-01T00:00:00",
            thread_id="bd-42",
            importance="high",
            cc=["a3"],
            ack_required=True,
            issue="bd-42",
            workspace="/ws",
        )

        assert env.sender == "a1"
        assert env.to == "a2"
        assert env.subject == "test"
        assert env.body == "hello"
        assert env.thread_id == "bd-42"
        assert env.cc == ["a3"]
        assert env.ack_required is True
        assert env.importance == "high"
        assert env.issue == "bd-42"
        assert env.workspace == "/ws"
