"""Automatic mail cleanup (2.1.0): retention setting, the pruning rule, the hourly throttle, the
cleanup tool, and the promise that pruning never fails a tool call or deletes fresh mail."""

import asyncio
import json
import math
import os
import sqlite3
import time

import pytest

from beads_village import messaging as M
from beads_village import state as st
from beads_village.tools import maintenance as mt
from beads_village.tools import messaging as tm

DAY = 86400


def run(coro):
    return asyncio.run(coro)


def call(tool, **args):
    return json.loads(run(tool(args)))


# ------------------------------------------------------------------ helpers


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / "mail" / "mail.db")
    yield path
    M.close_all_dbs()


def add(db_path, age_days, *, subject="old", body="", to=("all",), ack_required=False, created_at=None, sender="a1"):
    """Insert one message `age_days` old and return its id."""
    conn = M.get_db(db_path)
    ts = time.time() - age_days * DAY if created_at is None else created_at
    mid = M._insert_message(conn, sender, subject, body, list(to), ack_required=ack_required, created_at=ts)
    conn.commit()
    return mid


def ids(db_path):
    return [r[0] for r in M.get_db(db_path).execute("SELECT id FROM messages ORDER BY id")]


def count(db_path, table):
    return M.get_db(db_path).execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def ack(db_path, mid, agent):
    M.ack_message(db_path, mid, agent)


# ------------------------------------------------------------------ 1. retention setting


class TestRetentionEnv:
    @pytest.mark.parametrize("raw,want", [
        (None, 14), ("", 14), ("   ", 14), ("14", 14), ("1", 1), ("30", 30), (" 7 ", 7), ("3650", 3650),
        ("0", 0), ("007", 7),
    ])
    def test_valid_values(self, monkeypatch, capsys, raw, want):
        if raw is None:
            monkeypatch.delenv("BEADS_MAIL_RETENTION_DAYS", raising=False)
        else:
            monkeypatch.setenv("BEADS_MAIL_RETENTION_DAYS", raw)
        assert st._mail_retention_from_env() == want
        assert capsys.readouterr().err == ""

    @pytest.mark.parametrize("raw", [
        "abc", "-1", "1.5", "1e3", "3651", "99999", "100000", "9" * 5000, "٣", "1 2", "0x10", "+5", "NaN", "inf",
        "14\n15",
    ])
    def test_invalid_values_use_default_and_warn(self, monkeypatch, capsys, raw):
        monkeypatch.setenv("BEADS_MAIL_RETENTION_DAYS", raw)
        assert st._mail_retention_from_env() == 14
        err = capsys.readouterr().err
        assert "BEADS_MAIL_RETENTION_DAYS" in err and len(err) < 400  # a huge value is not echoed whole

    def test_module_default_is_fourteen(self):
        assert st.DEFAULT_MAIL_RETENTION_DAYS == 14
        assert isinstance(st.MAIL_RETENTION_DAYS, int)


# ------------------------------------------------------------------ 2. the pruning rule


class TestPruneRule:
    def test_old_goes_fresh_stays(self, db):
        old, new = add(db, 15), add(db, 13)
        assert M.prune_messages(db, 14) == 1
        assert ids(db) == [new] and old not in ids(db)

    def test_receipts_and_recipients_of_deleted_mail_go_too(self, db):
        old = add(db, 20, to=("agent-x", "all"))
        keep = add(db, 1, to=("agent-x",))
        M.recv_messages(db, "agent-x")  # writes receipts for both
        assert count(db, "receipts") == 2 and count(db, "message_recipients") == 3
        M.prune_messages(db, 14)
        assert ids(db) == [keep]
        assert count(db, "receipts") == 1 and count(db, "message_recipients") == 1
        left = M.get_db(db).execute("SELECT DISTINCT message_id FROM receipts").fetchall()
        assert [r[0] for r in left] == [keep]
        assert old not in [r[0] for r in M.get_db(db).execute("SELECT message_id FROM message_recipients")]

    def test_search_no_longer_finds_deleted_mail(self, db):
        add(db, 30, subject="zebrafish migration", body="zebrafish")
        add(db, 1, subject="zebrafish today", body="zebrafish")
        assert len(M.search_messages(db, "zebrafish", agent="agent-x")) == 2
        M.prune_messages(db, 14)
        found = M.search_messages(db, "zebrafish", agent="agent-x")
        assert [f["s"] for f in found] == ["zebrafish today"]

    def test_foreign_keys_hold(self, db):
        add(db, 30)
        M.prune_messages(db, 14)
        assert M.get_db(db).execute("PRAGMA foreign_key_check").fetchall() == []

    def test_cleanup_messages_delegates_to_the_same_rule(self, db):
        add(db, 30)
        keep = add(db, 30, to=("agent-x",), ack_required=True)  # unacked, within 4x
        assert M.cleanup_messages(days=14, db_path=db) == {"deleted": 1}
        assert ids(db) == [keep]


class TestAckRule:
    """ack_required mail is kept past the retention while some recipient has not acked, and dropped
    at 4x the retention whatever its state."""

    def test_unacked_direct_message_kept_then_dropped_after_4x(self, db):
        m = add(db, 20, to=("agent-x",), ack_required=True)
        M.prune_messages(db, 14)
        assert ids(db) == [m]  # 20d old, 14d retention, unacked: kept
        add(db, 0)  # unrelated
        M.prune_messages(db, 14, now=time.time() + 36 * DAY)  # 56d old = 4 x 14: now past the limit
        assert m not in ids(db)

    def test_exactly_inside_4x_is_kept(self, db):
        m = add(db, 55, to=("agent-x",), ack_required=True)
        M.prune_messages(db, 14)
        assert ids(db) == [m]
        M.prune_messages(db, 14, now=time.time() + 2 * DAY)  # now 57d old > 56d
        assert ids(db) == []

    def test_acked_message_goes_at_retention(self, db):
        m = add(db, 20, to=("agent-x",), ack_required=True)
        ack(db, m, "agent-x")
        M.prune_messages(db, 14)
        assert m not in ids(db)

    def test_one_of_two_recipients_acked_is_kept(self, db):
        m = add(db, 20, to=("agent-x", "agent-y"), ack_required=True)
        ack(db, m, "agent-x")
        M.prune_messages(db, 14)
        assert m in ids(db)
        ack(db, m, "agent-y")
        M.prune_messages(db, 14)
        assert m not in ids(db)

    def test_broadcast_ack_required_waits_for_4x(self, db):
        m = add(db, 20, to=("all",), ack_required=True)
        ack(db, m, "agent-x")  # one agent acking does not prove the others did
        M.prune_messages(db, 14)
        assert m in ids(db)

    def test_ack_not_required_never_waits(self, db):
        m = add(db, 15, to=("agent-x",), ack_required=False)
        M.prune_messages(db, 14)
        assert m not in ids(db)

    def test_ack_reply_is_plain_mail(self, db):
        m = add(db, 1, to=("agent-x",), ack_required=True, sender="a1")
        ack(db, m, "agent-x")
        reply = max(ids(db))
        assert reply != m
        M.get_db(db).execute("UPDATE messages SET created_at = ? WHERE id = ?", (time.time() - 20 * DAY, reply))
        M.get_db(db).commit()
        M.prune_messages(db, 14)
        assert reply not in ids(db)


# ------------------------------------------------------------------ 3. automatic prune and throttle


class TestAutoPrune:
    def test_prunes_on_first_call(self, db):
        add(db, 30)
        keep = add(db, 1)
        assert M.auto_prune(db, 14) == 1
        assert ids(db) == [keep]

    def test_retention_zero_turns_it_off(self, db):
        old = add(db, 400)
        assert M.auto_prune(db, 0) == 0
        assert ids(db) == [old]

    def test_default_retention_comes_from_state(self, db, monkeypatch):
        add(db, 30)
        monkeypatch.setattr(st, "MAIL_RETENTION_DAYS", 60)
        assert M.auto_prune(db) == 0
        monkeypatch.setattr(st, "MAIL_RETENTION_DAYS", 14)
        M.get_db(db).execute("DELETE FROM mail_meta")
        M.get_db(db).commit()
        assert M.auto_prune(db) == 1

    def test_at_most_once_per_hour_per_db(self, db):
        t0 = time.time()
        add(db, 30)
        assert M.auto_prune(db, 14, now=t0) == 1
        add(db, 30)
        assert M.auto_prune(db, 14, now=t0 + 1800) == 0  # 30 min later: throttled
        assert len(ids(db)) == 1
        assert M.auto_prune(db, 14, now=t0 + 3601) == 1  # after the hour
        assert ids(db) == []

    def test_throttle_is_stored_in_the_db_so_other_processes_see_it(self, db):
        add(db, 30)
        assert M.auto_prune(db, 14) == 1
        M.close_all_dbs()  # a second server process has its own connection and its own memory
        add(db, 30)
        assert M.auto_prune(db, 14) == 0
        stamp = M.get_db(db).execute("SELECT value FROM mail_meta WHERE key='last_prune'").fetchone()[0]
        assert abs(stamp - time.time()) < 60

    def test_clock_that_went_back_does_not_block_pruning_for_ever(self, db):
        add(db, 30)
        M.get_db(db).execute("INSERT INTO mail_meta(key, value) VALUES ('last_prune', ?)", (time.time() + 400 * DAY,))
        M.get_db(db).commit()
        assert M.auto_prune(db, 14) == 1

    @pytest.mark.parametrize("junk", ["abc", None, "", b"\x00\x01"])
    def test_junk_stamp_is_ignored(self, db, junk):
        add(db, 30)
        M.get_db(db).execute("INSERT OR REPLACE INTO mail_meta(key, value) VALUES ('last_prune', ?)", (junk,))
        M.get_db(db).commit()
        assert M.auto_prune(db, 14) == 1

    def test_nothing_to_delete_still_sets_the_stamp(self, db):
        add(db, 1)
        assert M.auto_prune(db, 14) == 0
        assert M.get_db(db).execute("SELECT COUNT(*) FROM mail_meta").fetchone()[0] == 1

    def test_db_made_before_2_1_0_gets_the_meta_table(self, tmp_path):
        path = str(tmp_path / "old" / "mail.db")
        M.get_db(path)
        M.close_all_dbs()
        c = sqlite3.connect(path)
        c.execute("DROP TABLE mail_meta")
        c.commit()
        c.close()
        try:
            assert M.auto_prune(path, 14) == 0
            assert M.get_db(path).execute("SELECT COUNT(*) FROM mail_meta").fetchone()[0] == 1
        finally:
            M.close_all_dbs()


# ------------------------------------------------------------------ 4. disk space


class TestSpace:
    def test_file_shrinks_after_a_prune(self, db):
        blob = "x" * 20000
        for _ in range(300):
            add(db, 30, body=blob)
        add(db, 1)
        M.get_db(db).execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        big = os.path.getsize(db)
        assert big > 3_000_000
        assert M.prune_messages(db, 14) == 300
        assert os.path.getsize(db) + os.path.getsize(db + "-wal") < big / 5

    def test_new_db_is_incremental_vacuum(self, db):
        assert M.get_db(db).execute("PRAGMA auto_vacuum").fetchone()[0] == 2

    def test_old_db_without_auto_vacuum_is_rebuilt_once(self, tmp_path):
        path = str(tmp_path / "legacy" / "mail.db")
        os.makedirs(os.path.dirname(path), mode=0o700)
        c = sqlite3.connect(path)
        c.executescript(M._SCHEMA)  # a database made before this change: auto_vacuum off
        c.close()
        try:
            assert M.get_db(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 0
            for _ in range(100):
                add(path, 30, body="y" * 20000)
            M.get_db(path).execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            big = os.path.getsize(path)
            M.prune_messages(path, 14)
            assert M.get_db(path).execute("PRAGMA auto_vacuum").fetchone()[0] == 2
            assert os.path.getsize(path) < big / 5
        finally:
            M.close_all_dbs()


# ------------------------------------------------------------------ 5. never fails a tool call


class TestNeverFails:
    def test_auto_prune_swallows_every_error(self, db, monkeypatch):
        add(db, 30)

        def boom(*a, **k):
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(M, "_prune", boom)
        assert M.auto_prune(db, 14) == 0

    def test_failure_is_not_retried_on_every_call(self, db, monkeypatch):
        calls = []

        def boom(*a, **k):
            calls.append(1)
            raise sqlite3.OperationalError("database is locked")

        monkeypatch.setattr(M, "_prune", boom)
        t0 = time.time()
        M.auto_prune(db, 14, now=t0)
        M.auto_prune(db, 14, now=t0 + 10)
        M.auto_prune(db, 14, now=t0 + 20)
        assert len(calls) == 1
        M.auto_prune(db, 14, now=t0 + 400)
        assert len(calls) == 2

    def test_unusable_db_path_is_swallowed(self, tmp_path):
        bad = tmp_path / "file"
        bad.write_text("not a directory")
        assert M.auto_prune(str(bad / "mail.db"), 14) == 0

    def test_garbage_db_file_is_swallowed(self, tmp_path):
        d = tmp_path / "g"
        d.mkdir(mode=0o700)
        (d / "mail.db").write_bytes(b"this is not sqlite" * 100)
        assert M.auto_prune(str(d / "mail.db"), 14) == 0

    def test_locked_db_gives_up_quickly(self, db):
        add(db, 30)
        other = sqlite3.connect(db, timeout=0.1)
        other.execute("BEGIN IMMEDIATE")  # another agent holds the write lock
        try:
            t = time.monotonic()
            assert M.auto_prune(db, 14) == 0
            assert time.monotonic() - t < 4
            assert ids(db) != []  # nothing half done
        finally:
            other.rollback()
            other.close()

    def test_a_failed_compaction_does_not_undo_the_delete(self, db, monkeypatch):
        add(db, 30)

        def boom(conn):
            raise sqlite3.OperationalError("disk I/O error")

        monkeypatch.setattr(M, "_compact", boom)
        assert M.auto_prune(db, 14) == 0  # compaction failed after the commit: swallowed
        assert ids(db) == []  # the delete itself was committed in one piece

    def test_a_failed_delete_rolls_back_whole(self, db):
        add(db, 30, to=("agent-x",))
        M.get_db(db).execute("CREATE TRIGGER boom BEFORE DELETE ON messages BEGIN SELECT RAISE(ABORT, 'no'); END")
        M.get_db(db).commit()
        before = (count(db, "messages"), count(db, "message_recipients"))
        assert M.auto_prune(db, 14) == 0
        assert (count(db, "messages"), count(db, "message_recipients")) == before
        assert count(db, "mail_meta") == 0  # no stamp: the next call retries

    def test_tool_msg_still_works_when_pruning_blows_up(self, ws, agent, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("prune exploded")

        monkeypatch.setattr(M, "_prune", boom)
        out = call(tm.tool_msg, subj="hello", body="x")
        assert out["ok"] == 1
        assert call(tm.tool_inbox, all=True)


# ------------------------------------------------------------------ 6. tools: both mailboxes, open, hourly


def seed_both(old_days=30):
    """One old and one fresh message in the workspace mailbox and in the team mailbox."""
    out = {}
    for name, path in (("ws", st.mail_db_path()), ("team", st.global_mail_db_path())):
        out[name] = (path, add(path, old_days, subject=f"old-{name}"), add(path, 1, subject=f"new-{name}"))
    return out


class TestToolsPrune:
    def test_first_use_of_both_mailboxes_prunes_them(self, ws, agent):
        seeded = seed_both()
        M.close_all_dbs()
        run(tm.send_msg("hello"))
        run(tm.send_msg("hello team", global_broadcast=True))
        for path, old, new in seeded.values():
            assert old not in ids(path) and new in ids(path)

    def test_inbox_search_and_ack_open_the_mailbox_too(self, ws, agent):
        seeded = seed_both()
        M.close_all_dbs()
        call(tm.tool_inbox)  # opens both
        for path, old, new in seeded.values():
            assert old not in ids(path) and new in ids(path)

    def test_search_does_not_find_pruned_mail(self, ws, agent):
        path = st.mail_db_path()
        add(path, 30, subject="quokka plan", to=(agent,))
        add(path, 1, subject="quokka today", to=(agent,))
        M.close_all_dbs()
        hits = call(tm.tool_search_messages, query="quokka")
        assert [h["s"] for h in hits] == ["quokka today"]

    def test_hourly_throttle_during_normal_use(self, ws, agent):
        run(tm.send_msg("first"))  # opens, prunes, stamps
        path = st.mail_db_path()
        late = add(path, 30)
        run(tm.send_msg("second"))
        assert late in ids(path)  # within the hour: not pruned again
        M.get_db(path).execute("UPDATE mail_meta SET value = ? WHERE key='last_prune'", (time.time() - 2 * 3600,))
        M.get_db(path).commit()
        run(tm.send_msg("third"))
        assert late not in ids(path)

    def test_retention_zero_keeps_everything_in_tools(self, ws, agent, monkeypatch):
        monkeypatch.setattr(st, "MAIL_RETENTION_DAYS", 0)
        path = st.mail_db_path()
        old = add(path, 500)
        run(tm.send_msg("hi"))
        assert old in ids(path)

    def test_init_prunes_both_mailboxes(self, br_ws, agent):
        from beads_village.tools import lifecycle as lc

        seeded = seed_both()
        M.close_all_dbs()
        out = json.loads(run(lc.tool_init({})))
        assert out.get("ok") == 1, out
        for path, old, new in seeded.values():
            assert old not in ids(path) and new in ids(path)

    def test_unacked_ack_required_survives_the_tool_path(self, ws, agent):
        path = st.mail_db_path()
        keep = add(path, 20, to=(agent,), ack_required=True)
        M.close_all_dbs()
        run(tm.send_msg("x"))
        assert keep in ids(path)


class TestCleanupTool:
    def test_counts_mail_of_both_mailboxes(self, ws, agent):
        seeded = seed_both(old_days=10)
        M.close_all_dbs()
        out = call(mt.tool_cleanup, days=5, issues=False)
        assert out["ok"] == 1 and out["mail_pruned"] == 2
        for path, old, new in seeded.values():
            assert old not in ids(path) and new in ids(path)
        for key in ("days", "context_pruned", "locks_expired", "cleaned", "hint"):
            assert key in out  # existing outputs stay

    def test_default_days_is_two(self, ws, agent):
        path = st.mail_db_path()
        add(path, 3)
        keep = add(path, 1)
        out = call(mt.tool_cleanup)
        assert out["days"] == 2 and out["mail_pruned"] == 1
        assert ids(path) == [keep]

    def test_runs_even_when_auto_cleanup_is_off(self, ws, agent, monkeypatch):
        monkeypatch.setattr(st, "MAIL_RETENTION_DAYS", 0)
        path = st.mail_db_path()
        add(path, 40)
        assert call(mt.tool_cleanup, days=14)["mail_pruned"] == 1

    def test_ignores_the_hourly_throttle(self, ws, agent):
        path = st.mail_db_path()
        run(tm.send_msg("first"))  # stamps
        add(path, 40)
        assert call(mt.tool_cleanup, days=14)["mail_pruned"] == 1

    def test_does_not_create_a_mailbox(self, ws, agent):
        out = call(mt.tool_cleanup, days=1)
        assert out["mail_pruned"] == 0
        assert not os.path.exists(st.mail_db_path())
        assert not os.path.exists(st.global_mail_db_path())

    def test_unacked_mail_kept_by_cleanup_too(self, ws, agent):
        path = st.mail_db_path()
        keep = add(path, 20, to=(agent,), ack_required=True)
        out = call(mt.tool_cleanup, days=14)
        assert out["mail_pruned"] == 0 and ids(path) == [keep]
        assert call(mt.tool_cleanup, days=4)["mail_pruned"] == 1  # 20d > 4 x 4d

    def test_a_broken_mailbox_is_reported_not_raised(self, ws, agent, monkeypatch):
        def boom(*a, **k):
            raise sqlite3.DatabaseError("malformed")

        path = st.mail_db_path()
        add(path, 40)
        M.close_all_dbs()
        monkeypatch.setattr(M, "prune_messages", boom)
        out = call(mt.tool_cleanup, days=1)
        assert out["ok"] == 1 and out["mail_pruned"] == 0 and out.get("mail_error")

    def test_one_broken_mailbox_does_not_hide_the_other(self, ws, agent, monkeypatch):
        seeded = seed_both(old_days=10)
        M.close_all_dbs()
        real = M.prune_messages

        def pick(db_path, *a, **k):
            if db_path == st.mail_db_path():
                raise sqlite3.DatabaseError("malformed")
            return real(db_path, *a, **k)

        monkeypatch.setattr(M, "prune_messages", pick)
        out = call(mt.tool_cleanup, days=5)
        assert out["mail_pruned"] == 1 and out.get("mail_error")
        assert seeded["team"][1] not in ids(seeded["team"][0])

    @pytest.mark.parametrize("bad", [-1, 3651, "x", 1.5])
    def test_days_schema_unchanged(self, bad):
        from beads_village.tools import TOOLS

        props = TOOLS["cleanup"]["input"]["properties"]["days"]
        assert (props["minimum"], props["maximum"]) == (0, 3650)


# ------------------------------------------------------------------ 7. break checks: fresh mail is never deleted


class TestBreak:
    def test_created_at_in_the_future_is_kept(self, db):
        m = add(db, 0, created_at=time.time() + 1000 * DAY)
        M.prune_messages(db, 1)
        assert m in ids(db)

    def test_non_numeric_created_at_is_kept(self, db):
        add(db, 1)
        c = M.get_db(db)
        c.execute(
            "INSERT INTO messages (sender, subject, created_at) VALUES ('a','text-ts','2020-01-01')"
        )
        c.execute("INSERT INTO messages (sender, subject, created_at) VALUES ('a','blob-ts', x'00')")
        c.commit()
        n = count(db, "messages")
        M.prune_messages(db, 14)
        assert count(db, "messages") == n

    def test_infinite_created_at_is_kept_and_nan_cannot_be_stored(self, db):
        c = M.get_db(db)
        c.execute("INSERT INTO messages (sender, subject, created_at) VALUES ('a','inf-ts', ?)", (float("inf"),))
        c.commit()
        with pytest.raises(sqlite3.IntegrityError):  # NaN is stored as NULL, which NOT NULL refuses
            c.execute("INSERT INTO messages (sender, subject, created_at) VALUES ('a','nan-ts', ?)", (float("nan"),))
        c.rollback()
        M.prune_messages(db, 14)
        assert c.execute("SELECT COUNT(*) FROM messages WHERE subject='inf-ts'").fetchone()[0] == 1

    def test_clock_set_back_deletes_nothing(self, db):
        m = add(db, 1)
        M.prune_messages(db, 14, now=time.time() - 3000 * DAY)
        M.auto_prune(db, 14, now=time.time() - 3000 * DAY)
        assert ids(db) == [m]

    def test_negative_or_junk_retention_refused(self, db):
        m = add(db, 1)
        for bad in (-1, float("nan"), float("inf"), None, "7", True, 3651, 10**9):
            with pytest.raises((ValueError, TypeError)):
                M.prune_messages(db, bad)
        assert ids(db) == [m]

    def test_longest_retention_keeps_what_is_inside_it(self, db):
        m = add(db, 3649)
        M.prune_messages(db, 3650)
        assert m in ids(db)

    def test_two_connections_prune_once(self, db):
        """Two server processes share one team mailbox: only one of them prunes inside the hour."""
        for _ in range(50):
            add(db, 30)
        keep = add(db, 1)
        a, b = M._open_db(db), M._open_db(db)
        try:
            now = time.time()
            first = M._prune(a, 14, now, throttle=True)
            second = M._prune(b, 14, now + 5, throttle=True)
            assert (first, second) == (50, 0)
            assert ids(db) == [keep]
        finally:
            a.close()
            b.close()


# ------------------------------------------------------------------ 8. legacy import, docs, version


def test_legacy_files_older_than_the_retention_go_after_import(ws, agent):
    d = ws / ".mail"
    d.mkdir()
    (d / "1000_a.json").write_text(json.dumps({"s": "ancient", "t": "all"}))
    (d / f"{int(time.time())}_b.json").write_text(json.dumps({"s": "fresh", "t": "all"}))
    got = call(tm.tool_inbox, all=True, **{"global": False})
    assert [m["s"] for m in got] == ["fresh"]


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(REPO, *parts), encoding="utf-8") as f:
        return f.read()


def test_version_is_2_1_0_everywhere():
    import beads_village

    assert beads_village.__version__ == "2.1.0"
    assert json.loads(_read("package.json"))["version"] == "2.1.0"
    assert 'version = "2.1.0"' in _read("pyproject.toml")
    readme = _read("README.md")
    assert "beads-village@2.1.0" in readme and "beads-village@2.0" not in readme


def test_changelog_has_2_1_0_above_2_0_1():
    text = _read("CHANGELOG.md")
    assert 0 <= text.index("## 2.1.0 - 2026-12-01") < text.index("## 2.0.1")
    assert "BEADS_MAIL_RETENTION_DAYS" in text and "mail_pruned" in text


@pytest.mark.parametrize("doc", ["README.md", "AGENTS.md", "AGENTS-LITE.md", os.path.join("docs", "SETUP.md")])
def test_docs_name_the_setting(doc):
    assert "BEADS_MAIL_RETENTION_DAYS" in _read(doc)


def test_agents_md_states_the_rule_and_the_cleanup_output():
    text = _read("AGENTS.md")
    assert "mail_pruned" in text and "4 x R" in text and "mail_meta" in text


# ------------------------------------------------------------------ 9. several agents open one mailbox while one prunes
# (regression: closing an fd on the db file after connect dropped SQLite's POSIX locks: "locking protocol")


def test_concurrent_servers_open_and_prune_one_mailbox(tmp_path):
    import subprocess
    import sys

    path = str(tmp_path / "box" / "mail.db")
    conn = M.get_db(path)
    now = time.time()
    with conn:
        for i in range(20000):
            cur = conn.execute(
                "INSERT INTO messages (sender, subject, body, created_at) VALUES ('a', ?, 'b', ?)",
                (f"s{i}", now - (i % 40) * DAY),
            )
            conn.execute("INSERT INTO message_recipients (message_id, recipient) VALUES (?, 'all')", (cur.lastrowid,))
    M.close_all_dbs()
    code = (
        "import sys, time\n"
        f"sys.path.insert(0, {REPO!r})\n"
        "from beads_village import messaging as M\n"
        "n = M.auto_prune(sys.argv[1], 14)\n"
        "c = M.get_db(sys.argv[1])  # a plain open must work too, right after a prune\n"
        "print(n, c.execute('SELECT COUNT(*) FROM messages').fetchone()[0])\n"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", code, path], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(5)
    ]
    outs = [p.communicate(timeout=60) for p in procs]
    assert all(p.returncode == 0 for p in procs), outs
    assert not any("skipped" in e for _, e in outs), outs  # no prune failed
    deleted = sorted(int(o.split()[0]) for o, _ in outs)
    assert deleted[:-1] == [0, 0, 0, 0] and deleted[-1] == 20000 - 20000 // 40 * 14, deleted  # exactly one pass did the work
    assert all(int(o.split()[1]) == 20000 // 40 * 14 for o, _ in outs), outs
