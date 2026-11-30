from unittest.mock import patch
import asyncio
import json
import os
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

    local_db = os.path.join(mail, "mail.db")
    global_db = os.path.join(global_mail, "mail.db")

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
                    with mock.patch(
                        "beads_village.state.mail_db_path", return_value=local_db
                    ):
                        with mock.patch(
                            "beads_village.state.global_mail_db_path",
                            return_value=global_db,
                        ):
                            yield {
                                "ws": ws,
                                "mail": mail,
                                "global_mail": global_mail,
                                "local_db": local_db,
                                "global_db": global_db,
                                "tmp": tmp_path,
                            }


@pytest.fixture(autouse=True)
def _close_dbs():
    """Close all cached DB connections after each test."""
    yield
    from beads_village.messaging import close_all_dbs
    close_all_dbs()


def _write_msg(directory, msg_dict, age_seconds=0):
    """Write a legacy JSON message file (for migration tests)."""
    ts = time.time() - age_seconds
    fname = f"{ts:.6f}_{os.urandom(3).hex()}.json"
    path = os.path.join(directory, fname)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(msg_dict, f)
    return path


class TestEnvelopeLegacy:
    """Backward compat: MessageEnvelope / create_envelope / envelope_to_dict."""

    def test_basic_send_receive(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env = create_envelope(subject="test", sender="agent-test", to="all")
        d = envelope_to_dict(env)

        assert d["s"] == "test"
        assert d["f"] == "agent-test"
        assert d["t"] == "all"
        assert "ts" in d

    def test_thread_id_defaults_and_custom(self, mail_env):
        from beads_village.messaging import create_envelope, envelope_to_dict

        env_default = create_envelope(subject="x", sender="a1", to="all")
        assert env_default.thread_id == ""

        env_custom = create_envelope(
            subject="x", sender="a1", to="all", thread_id="br-42"
        )
        d = envelope_to_dict(env_custom)
        assert d["thread"] == "br-42"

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

    def test_envelope_has_all_fields(self, mail_env):
        from beads_village.messaging import MessageEnvelope

        env = MessageEnvelope(
            sender="a1",
            to="a2",
            subject="test",
            body="hello",
            timestamp="2024-01-01T00:00:00",
            thread_id="br-42",
            importance="high",
            cc=["a3"],
            ack_required=True,
            issue="br-42",
            workspace="/ws",
        )
        assert env.sender == "a1"
        assert env.to == "a2"
        assert env.subject == "test"
        assert env.body == "hello"
        assert env.thread_id == "br-42"
        assert env.cc == ["a3"]
        assert env.ack_required is True
        assert env.importance == "high"


class TestSQLiteSendReceive:
    def test_send_and_recv(self, mail_env):
        from beads_village.messaging import send_message, recv_messages

        db = mail_env["local_db"]
        send_message(db, sender="a1", subject="hello", body="world", to="all")
        msgs = recv_messages(db, agent="agent-test", n=5)

        assert len(msgs) == 1
        assert msgs[0]["s"] == "hello"
        assert msgs[0]["b"] == "world"
        assert msgs[0]["f"] == "a1"

    def test_recv_filters_by_recipient(self, mail_env):
        from beads_village.messaging import send_message, recv_messages

        db = mail_env["local_db"]
        send_message(db, sender="a1", subject="for-all", to="all")
        send_message(db, sender="a1", subject="for-bob", to="bob")
        send_message(db, sender="a1", subject="for-agent-test", to="agent-test")

        msgs = recv_messages(db, agent="agent-test", n=10)
        subjects = [m["s"] for m in msgs]
        assert "for-all" in subjects
        assert "for-agent-test" in subjects
        assert "for-bob" not in subjects

    def test_recv_filters_by_thread(self, mail_env):
        from beads_village.messaging import send_message, recv_messages

        db = mail_env["local_db"]
        send_message(db, sender="a1", subject="t1", to="all", thread_id="thread-A")
        send_message(db, sender="a1", subject="t2", to="all", thread_id="thread-B")
        send_message(db, sender="a1", subject="t3", to="all", thread_id="thread-A")

        msgs = recv_messages(db, agent="agent-test", n=10, thread="thread-A")
        subjects = [m["s"] for m in msgs]
        assert "t1" in subjects
        assert "t3" in subjects
        assert "t2" not in subjects

    def test_recv_unread_only(self, mail_env):
        from beads_village.messaging import send_message, recv_messages

        db = mail_env["local_db"]
        send_message(db, sender="a1", subject="first", to="all")

        # First read marks it as read
        recv_messages(db, agent="agent-test", n=10)

        send_message(db, sender="a1", subject="second", to="all")

        # Unread only should return only the second
        msgs = recv_messages(db, agent="agent-test", n=10, unread_only=True)
        assert len(msgs) == 1
        assert msgs[0]["s"] == "second"

    def test_cc_recipients(self, mail_env):
        from beads_village.messaging import send_message, recv_messages

        db = mail_env["local_db"]
        send_message(db, sender="a1", subject="cc-test", to="bob", cc=["agent-test"])

        msgs = recv_messages(db, agent="agent-test", n=10)
        assert len(msgs) == 1
        assert msgs[0]["s"] == "cc-test"


class TestAckMessage:
    def test_ack_message(self, mail_env):
        from beads_village.messaging import send_message, ack_message, recv_messages

        db = mail_env["local_db"]
        result = send_message(
            db, sender="a1", subject="ack-me", to="agent-test", ack_required=True
        )
        msg_id = result["id"]

        ack_result = ack_message(db, msg_id, "agent-test")
        assert ack_result["acked"] is True
        assert ack_result["message_id"] == msg_id

        # Auto-reply should be sent
        msgs = recv_messages(db, agent="a1", n=10)
        ack_replies = [m for m in msgs if "ACK:" in m["s"]]
        assert len(ack_replies) == 1

    def test_double_ack_noop(self, mail_env):
        from beads_village.messaging import send_message, ack_message

        db = mail_env["local_db"]
        result = send_message(db, sender="a1", subject="x", to="agent-test")
        msg_id = result["id"]

        ack_message(db, msg_id, "agent-test")
        second = ack_message(db, msg_id, "agent-test")
        assert second["acked"] is False


class TestSearchMessages:
    def test_search_fts(self, mail_env):
        from beads_village.messaging import send_message, search_messages

        db = mail_env["local_db"]
        send_message(db, sender="a1", subject="deploy failed", body="production error", to="all")
        send_message(db, sender="a1", subject="meeting notes", body="weekly sync", to="all")

        results = search_messages(db, "deploy", agent="agent-test")
        assert len(results) >= 1
        assert results[0]["s"] == "deploy failed"

    def test_search_body(self, mail_env):
        from beads_village.messaging import send_message, search_messages

        db = mail_env["local_db"]
        send_message(db, sender="a1", subject="update", body="fixed authentication bug", to="all")

        results = search_messages(db, "authentication", agent="agent-test")
        assert len(results) >= 1


class TestCleanupMessages:
    def test_cleanup_sqlite(self, mail_env):
        from beads_village.messaging import send_message, cleanup_messages, get_db

        db = mail_env["local_db"]
        conn = get_db(db)

        # Insert an old message directly
        old_ts = time.time() - (10 * 86400)
        conn.execute(
            "INSERT INTO messages (sender, subject, body, thread_id, importance, "
            "ack_required, workspace, is_global, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("a1", "old", "", "", "normal", 0, "", 0, old_ts),
        )
        conn.execute(
            "INSERT INTO message_recipients (message_id, recipient) VALUES (?, ?)",
            (1, "all"),
        )
        conn.commit()

        send_message(db, sender="a1", subject="new", to="all")

        result = cleanup_messages(days=7, db_path=db)
        assert result["deleted"] >= 1

        # Verify the new message is still there
        count = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        assert count == 1

    def test_cleanup_legacy_json(self, mail_env):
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


class TestMigration:
    def test_migrate_json_to_sqlite(self, mail_env):
        from beads_village.messaging import migrate_json_to_sqlite, recv_messages

        # Write legacy JSON messages
        _write_msg(
            mail_env["mail"],
            {"f": "a1", "t": "all", "s": "legacy1", "b": "body1", "thread": "t1",
             "imp": "normal", "ws": "", "cc": [], "ack_required": False},
        )
        _write_msg(
            mail_env["mail"],
            {"f": "a2", "t": "agent-test", "s": "legacy2", "b": "body2", "thread": "t2",
             "imp": "high", "ws": "", "cc": ["a3"], "ack_required": True},
        )

        db = mail_env["local_db"]
        result = migrate_json_to_sqlite(mail_env["mail"], db)
        assert result["migrated"] == 2
        assert result["skipped"] == 0

        # Verify migrated messages
        msgs = recv_messages(db, agent="agent-test", n=10)
        subjects = [m["s"] for m in msgs]
        assert "legacy1" in subjects
        assert "legacy2" in subjects

        # Verify JSON files moved to migrated/
        migrated_dir = os.path.join(mail_env["mail"], "migrated")
        assert os.path.isdir(migrated_dir)
        json_remaining = [f for f in os.listdir(mail_env["mail"]) if f.endswith(".json")]
        assert len(json_remaining) == 0


class TestToolMsg:
    def test_tool_msg_sends(self, mail_env):
        from beads_village.tools.messaging import tool_msg, recv_msgs

        result = json.loads(asyncio.run(tool_msg({"subj": "test msg", "body": "hello"})))
        assert result["ok"] == 1
        assert "id" in result

        msgs = asyncio.run(recv_msgs(n=5, include_global=False))
        assert len(msgs) >= 1
        assert msgs[0]["s"] == "test msg"


class TestToolInbox:
    def test_tool_inbox_returns_messages(self, mail_env):
        from beads_village.tools.messaging import tool_msg, tool_inbox

        asyncio.run(tool_msg({"subj": "inbox test"}))

        result = json.loads(asyncio.run(tool_inbox({"n": 5, "all": True})))
        assert len(result) >= 1
        assert result[0]["s"] == "inbox test"

    def test_inbox_hides_own_low_and_duplicate(self, mail_env):
        from beads_village.tools import messaging as tm

        msgs = [
            {"id": 1, "f": tm.AGENT, "s": "mine", "b": "", "ts": "1"},
            {"id": 2, "f": "other", "s": "lock", "b": "", "ts": "2", "imp": "low"},
            {"id": 3, "f": "other", "s": "join", "b": "x", "ts": "3"},
            {"id": 4, "f": "other", "s": "join", "b": "x", "ts": "4", "global": True},
            {"id": 5, "f": "other", "s": "real", "b": "y", "ts": "5", "imp": "high"},
        ]

        async def fake(*a, **k):
            return msgs

        with patch.object(tm, "recv_msgs", side_effect=fake):
            out = json.loads(asyncio.run(tm.tool_inbox({"n": 5})))
            full = json.loads(asyncio.run(tm.tool_inbox({"n": 5, "all": True})))
        assert [m["s"] for m in out] == ["join", "real"]
        assert out[1]["imp"] == "high"
        assert len(full) == 5


class TestToolSearchMessages:
    def test_tool_search_messages(self, mail_env):
        from beads_village.tools.messaging import tool_msg, tool_search_messages

        asyncio.run(tool_msg({"subj": "deploy notice", "body": "production release v2.0"}))
        asyncio.run(tool_msg({"subj": "lunch plans", "body": "meeting at noon"}))

        result = json.loads(asyncio.run(tool_search_messages({"query": "deploy"})))
        assert len(result) >= 1
        assert result[0]["s"] == "deploy notice"


class TestToolAckMessage:
    def test_tool_ack_message(self, mail_env):
        from beads_village.tools.messaging import tool_msg, tool_ack_message, tool_inbox

        msg_result = json.loads(asyncio.run(tool_msg({"subj": "ack test", "ack_required": True})))
        msg_id = msg_result["id"]

        ack_result = json.loads(asyncio.run(tool_ack_message({"id": msg_id})))
        assert ack_result["acked"] is True

    def test_tool_ack_requires_id(self, mail_env):
        from beads_village.tools.messaging import tool_ack_message

        result = json.loads(asyncio.run(tool_ack_message({})))
        assert "error" in result
