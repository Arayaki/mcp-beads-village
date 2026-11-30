"""R20: reverify-r19 P3-1..P3-3.

P3-1  `sync(accept=[ids])` imported the JSONL as it was at the call, not as the reviewer read it. The refusal now
      carries a `digest` of the bytes it judged (JSONL + history); `accept` needs `digest=` and imports only those bytes.
P3-2  a refusal without a JSONL line number said only CONFIG_ERROR: now a reason, and a hint to read the diff; a
      workspace with no database says "call init() first".
P3-3  six guards of the effect check that no test pinned (stale trial dirs, config copied to the trial, JSONL outside
      .beads, closed rows not held, after-state of every row, the source database opened read-only) + the trial timeout.
"""

import asyncio
import hashlib
import json
import os
import subprocess

import pytest

from beads_village import cli_backend as cb
from beads_village import state
from beads_village.cli_backend import BeadsBackend
from beads_village.dispatch import call_tool, validate_args
from beads_village.safety import ArgError
from beads_village.tools import TOOLS
from beads_village.tools import maintenance as mt

from .test_sec_r6 import backend, needs_br  # noqa: F401
from .test_sec_r8 import held, tamper  # noqa: F401
from .test_sec_r18 import LATER, call, doc, make_held, raw_br, refused, rows_of, still_held, write_lines  # noqa: F401

DIGEST = "0" * 64


def accept(ids, digest):
    return call(mt.tool_sync, accept=ids, digest=digest)


def first_refusal(h, **fields):
    """The digest a refused sync() hands out for a pending change to `h`."""
    out = call(mt.tool_sync)
    step = refused(out)
    assert step["ids"] == [h], out
    return step["digest"], out


# ============================================================ P3-1: accept is bound to the bytes that were judged


@needs_br
class TestAcceptIsBoundToTheReviewedBytes:
    def setup_pending(self, ws):
        h, _ = make_held(ws, 2)
        tamper(ws, h, assignee="agent-new")
        return h

    def test_r20_the_refusal_carries_a_sha256_digest_and_says_how_to_use_it(self, br_ws, agent):
        h = self.setup_pending(br_ws)
        digest, out = first_refusal(h)
        assert len(digest) == 64 and set(digest) <= set("0123456789abcdef")
        assert "digest" in out["results"][0]["err"]
        assert still_held(br_ws, h) is None

    def test_r20_the_digest_is_the_same_for_the_same_bytes_and_differs_when_one_byte_does(self, br_ws, agent):
        h = self.setup_pending(br_ws)
        d1, _ = first_refusal(h)
        d2, _ = first_refusal(h)
        assert d1 == d2
        p = br_ws / ".beads" / "issues.jsonl"
        p.write_bytes(p.read_bytes() + b"\n")  # a blank line: no effect on any row
        d3, _ = first_refusal(h)
        assert d3 != d1

    def test_r20_digest_formula_is_the_documented_one(self, br_ws, agent):
        """A person can recompute it: sha256 over a label and the length-framed JSONL and history bytes."""
        h = self.setup_pending(br_ws)
        digest, _ = first_refusal(h)
        data = (br_ws / ".beads" / "issues.jsonl").read_bytes()
        hist = br_ws / ".beads" / "issues.history.jsonl"
        tail = b"%d\n" % len(hist.read_bytes()) + hist.read_bytes() if hist.exists() else b"absent\n"
        want = hashlib.sha256(b"beads-village-accept-v1\n" + b"%d\n" % len(data) + data + tail).hexdigest()
        assert digest == want

    def test_r20_accept_with_the_digest_of_the_refusal_imports(self, br_ws, agent):
        h = self.setup_pending(br_ws)
        digest, _ = first_refusal(h)
        out = accept([h], digest)
        assert out["results"][0]["ok"] is True, out
        assert held(br_ws, h)[0] == "agent-new"

    def test_r20_a_row_changed_after_the_review_is_not_imported_and_the_new_digest_is_given(self, br_ws, agent):
        """The r19 repro (t13): the reviewer read 'H goes to agent-new'; then the row became agent-evil + tombstone."""
        h = self.setup_pending(br_ws)
        digest, _ = first_refusal(h)
        p, rows = rows_of(br_ws)
        write_lines(br_ws, [json.dumps(dict(r, assignee="agent-evil", status="tombstone", deleted_at=LATER, deleted_by="x",
                                            delete_reason="x", updated_at=LATER) if r["id"] == h else r) for r in rows])
        out = accept([h], digest)
        step = refused(out)
        assert step["ids"] == [h] and step["digest"] != digest and len(step["digest"]) == 64, out
        assert "not the one" in step["err"] or "changed since" in step["err"], out
        still_held(br_ws, h)
        # the reviewer reads the new diff and accepts the new digest: that, and only that, is imported
        out = accept([h], step["digest"])
        assert out["results"][0]["ok"] is True, out

    def test_r20_a_changed_row_that_was_not_the_reviewed_one_is_not_imported_either(self, br_ws, agent):
        h, ids = make_held(br_ws, 2)
        tamper(br_ws, h, assignee="agent-new")
        digest, _ = first_refusal(h)
        tamper(br_ws, ids[0], title="other row, other edit")  # no held row: harmless by itself, but the bytes are new
        out = accept([h], digest)
        step = refused(out)
        assert step["digest"] != digest
        still_held(br_ws, h)

    def test_r20_the_history_file_is_part_of_the_digest(self, br_ws, agent):
        h = self.setup_pending(br_ws)
        hist = br_ws / ".beads" / "issues.history.jsonl"
        assert hist.exists()
        d1, _ = first_refusal(h)
        hist.write_bytes(hist.read_bytes() + b"\n")  # a blank line: nothing for br, a different file
        d2, _ = first_refusal(h)
        assert d1 != d2
        out = accept([h], d1)  # reviewed with the old history file
        assert refused(out)["digest"] == d2
        still_held(br_ws, h)

    def test_r20_digest_frames_each_part_so_a_byte_cannot_move_between_them(self):
        rows = cb._Review({}, frozenset(), b"ab", b"c")
        assert rows.digest != cb._Review({}, frozenset(), b"a", b"bc").digest
        assert cb._Review({}, frozenset(), b"a", None).digest != cb._Review({}, frozenset(), b"a", b"").digest
        assert rows.digest == cb._Review({"x": ("a", "b")}, frozenset({"x"}), b"ab", b"c").digest  # bytes only

    def test_r20_a_wrong_or_forged_digest_is_refused(self, br_ws, agent):
        h = self.setup_pending(br_ws)
        step = refused(accept([h], DIGEST))
        assert step["ids"] == [h] and step["digest"] != DIGEST
        still_held(br_ws, h)

    def test_r20_the_backend_fails_closed_without_a_digest(self, br_ws):
        h, _ = make_held(br_ws, 2)
        tamper(br_ws, h, assignee="agent-new")
        refusal, proc = backend(br_ws, "agent-reviewer").run_import([h])
        assert proc is None and refusal and refusal["ids"] == [h] and len(refusal["digest"]) == 64
        still_held(br_ws, h)

    def test_r20_accept_still_covers_exactly_the_ids_named(self, br_ws, agent):
        h, ids = make_held(br_ws, 2)
        tamper(br_ws, h, assignee="agent-new")
        digest, _ = first_refusal(h)
        step = refused(accept([ids[0]], digest))  # right bytes, wrong id
        assert h in step["ids"]
        still_held(br_ws, h)

    def test_r20_a_claim_holder_still_cannot_accept_with_the_right_digest(self, br_ws, agent):
        h, _ = make_held(br_ws, 1)
        mine = json.loads(raw_br(br_ws, "create", "mine", "-t", "task", "--no-auto-flush", "--no-auto-import")[1])["id"]
        assert "error" not in backend(br_ws, "agent-test").run("update", mine, "--claim")
        assert raw_br(br_ws, "sync", "--flush-only")[0] == 0
        tamper(br_ws, h, assignee="agent-new")
        digest, _ = first_refusal(h)
        step = refused(accept([h], digest))
        assert "holds a claim" in step["err"]
        still_held(br_ws, h)

    @pytest.mark.parametrize("args", [
        {"accept": ["br-1"]},                       # accept without the digest
        {"digest": DIGEST},                         # digest without accept
        {"accept": ["br-1"], "digest": "abc"},      # too short
        {"accept": ["br-1"], "digest": "G" * 64},   # not hex
        {"accept": ["br-1"], "digest": "A" * 64},   # upper case: the digest is lower case hex
        {"accept": ["br-1"], "digest": DIGEST + "0"},
    ])
    def test_r20_the_schema_requires_the_pair(self, args):
        with pytest.raises(ArgError):
            validate_args(TOOLS["sync"]["input"], args)

    def test_r20_the_pair_is_valid(self):
        got = validate_args(TOOLS["sync"]["input"], {"accept": ["br-1"], "digest": DIGEST})
        assert got == {"accept": ["br-1"], "digest": DIGEST}
        assert validate_args(TOOLS["sync"]["input"], {}) == {}

    def test_r20_accept_without_digest_through_the_server_is_32602(self, br_ws, agent):
        out = asyncio.run(call_tool("sync", {"accept": ["br-1"]}))
        assert out.ok is False and out.code == -32602, out

    def test_r20_digest_is_documented_wherever_accept_is(self):
        for f in ("AGENTS.md", "AGENTS-LITE.md", "README.md", os.path.join("docs", "THREAT-MODEL.md"),
                  os.path.join("skills", "beads-village", "SKILL.md")):
            text = doc(f)
            for n, line in enumerate(text.splitlines(), 1):
                if "accept=[" in line or "accept=\"" in line:
                    assert "digest" in line, f"{f}:{n} shows accept= without digest: {line[:120]}"
        assert "digest" in TOOLS["sync"]["desc"]
        guides = doc("beads_village", "resources.py")  # the beads://workflow guides
        assert "accept=" not in guides or "digest" in guides

    def test_r20_the_sentences_that_were_false_are_now_true_in_the_code(self):
        """AGENTS.md, the comment in cli_backend.py and THREAT-MODEL said a row changed after the review is not covered."""
        def flat(*p):
            return " ".join(doc(*p).split())

        assert "digest" in flat("beads_village", "cli_backend.py").split("A reviewer vouches for the ids they name")[1][:400]
        assert "digest" in flat("AGENTS.md").split("changed after your review")[1][:200]
        assert "digest" in flat("docs", "THREAT-MODEL.md").split("An accepted id is checked against")[1][:300]


# ============================================================ P3-2: a reason and a hint


@needs_br
class TestRefusalsSayWhy:
    def test_r20_no_database_says_call_init_first(self, ws, agent):
        out = call(mt.tool_sync)
        errs = json.dumps(out)
        assert "init()" in errs and "CONFIG_ERROR" not in errs, out
        refusal, proc = backend(ws, "agent-reviewer").run_import()
        assert proc is None and refusal["code"] == "SYNC_CHECK_FAILED" and "init()" in refusal["error"]

    def test_r20_a_duplicate_external_ref_has_a_reason_and_the_read_the_diff_hint(self, br_ws, agent):
        h, _ = make_held(br_ws, 0, ref="EXT-9")
        p, rows = rows_of(br_ws)
        write_lines(br_ws, [json.dumps(r) for r in rows] + [json.dumps(dict(rows[0], id=h.rsplit("-", 1)[0] + "-dup1", title="d", external_ref="EXT-9", updated_at=LATER))])
        out = call(mt.tool_sync)
        step = out["results"][0]
        assert out["ok"] == 0 and step["ok"] is False, out
        assert step["hint"] == cb._CONFIG_HINT and "git diff" in step["hint"] and "doctor()" in step["hint"], step  # the file or the database
        assert "CONFIG_ERROR" in step["err"] and len(step["err"]) > len("cannot check the import: CONFIG_ERROR"), step
        assert "EXT-9" not in json.dumps(step)  # never br's own text: it can quote a peer's row
        still_held(br_ws, h)

    def test_r20_a_trial_refusal_without_a_line_has_the_hint_too(self, br_ws, agent, monkeypatch):
        h, _ = make_held(br_ws, 1)
        tamper(br_ws, h, title="x")
        real = BeadsBackend._run_trial

        def fail(self, snap, copy, t):
            raise cb._TrialError("br refuses this JSONL (CONFIG_ERROR).")

        monkeypatch.setattr(BeadsBackend, "_run_trial", fail)
        step = call(mt.tool_sync)["results"][0]
        assert "git diff" in step.get("hint", ""), step
        monkeypatch.setattr(BeadsBackend, "_run_trial", real)

    def test_r20_a_line_number_still_gets_its_hint(self, br_ws, agent):
        h, _ = make_held(br_ws, 0)
        p, rows = rows_of(br_ws)
        write_lines(br_ws, [json.dumps(r) for r in rows] + [json.dumps(rows[0])])  # duplicate id
        step = call(mt.tool_sync)["results"][0]
        assert "line" in step["err"] and step["hint"] == cb._READ_THE_DIFF, step  # a line number: the file is at fault


# ============================================================ P3-3: the six guards that no test pinned


def unassigned_status(ws, iid):
    """The status of `iid` when it has no assignee, else None."""
    from .test_sec_r6 import sh_br

    rec = json.loads(sh_br(str(ws), "show", iid, "--allow-stale", "--json", beads_dir=str(ws / ".beads")).stdout)
    rec = rec[0] if isinstance(rec, list) else rec
    return None if rec.get("assignee") else rec["status"]


def ws_dir(ws):
    return state.ws_data_dir(str(ws))


@needs_br
class TestPinnedGuards:
    def test_r20_m4_a_trial_dir_a_crash_left_is_removed_by_the_next_sync(self, br_ws, agent):
        h, _ = make_held(br_ws, 1)
        old = os.path.join(ws_dir(br_ws), "bv-trial-left")
        os.makedirs(os.path.join(old, ".beads"))
        with open(os.path.join(old, ".beads", "beads.db"), "wb") as f:
            f.write(b"x" * 1000)
        tamper(br_ws, h, title="peer edit")
        assert call(mt.tool_sync)["results"][0]["ok"] is True
        assert not os.path.exists(old)

    def test_r20_m5_the_config_and_metadata_br_reads_are_in_the_trial(self, br_ws, agent, monkeypatch):
        h, _ = make_held(br_ws, 1)
        beads = br_ws / ".beads"
        (beads / "config.yaml").write_text("issue_prefix: work\n")
        meta = beads / "metadata.json"
        assert meta.exists()
        seen = {}
        real = BeadsBackend._run_trial

        def spy(self, snap, copy, t):
            d = os.path.dirname(copy)
            for name in ("config.yaml", "metadata.json"):
                p = os.path.join(d, name)
                seen[name] = open(p, "rb").read() if os.path.isfile(p) else None
            return real(self, snap, copy, t)

        monkeypatch.setattr(BeadsBackend, "_run_trial", spy)
        tamper(br_ws, h, title="peer edit")
        assert call(mt.tool_sync)["results"][0]["ok"] is True
        assert seen == {"config.yaml": b"issue_prefix: work\n", "metadata.json": meta.read_bytes()}

    def test_r20_m8_a_jsonl_br_names_outside_beads_is_refused_by_the_village_too(self, br_ws, agent, monkeypatch, tmp_path):
        """br refuses an external path itself today; this line is the guard if it ever stops."""
        outside = tmp_path / "elsewhere.jsonl"
        outside.write_text("")
        real = BeadsBackend.run

        def run(self, *a, **k):
            if a[:2] == ("sync", "--reconcile"):
                return {"jsonl_path": str(outside)}
            return real(self, *a, **k)

        monkeypatch.setattr(BeadsBackend, "run", run)
        refusal, proc = backend(br_ws, "agent-reviewer").run_import()
        assert proc is None and refusal and "outside .beads" in refusal["error"], refusal

    def test_r20_m10_a_closed_issue_with_an_assignee_is_not_held(self, br_ws, agent):
        v = backend(br_ws, "agent-victim")
        h = json.loads(raw_br(br_ws, "create", "done work", "-t", "task", "--no-auto-flush", "--no-auto-import")[1])["id"]
        assert "error" not in v.run("update", h, "--claim")
        assert raw_br(br_ws, "close", h, "--no-auto-flush", "--no-auto-import")[0] == 0
        assert raw_br(br_ws, "sync", "--flush-only")[0] == 0
        p, rows = rows_of(br_ws)
        assert [r for r in rows if r["id"] == h][0]["status"] == "closed" and [r for r in rows if r["id"] == h][0].get("assignee")
        tamper(br_ws, h, assignee="agent-other")
        out = call(mt.tool_sync)
        assert out["results"][0]["ok"] is True, out  # nobody holds a closed issue: no review needed
        assert held(br_ws, h) == ("agent-other", "closed")

    def test_r20_m11_a_reviewed_unassign_is_imported_not_put_back(self, br_ws, agent):
        h, _ = make_held(br_ws, 1)
        tamper(br_ws, h, assignee="", status="open")
        digest, _ = first_refusal(h)
        out = accept([h], digest)
        assert out["results"][0]["ok"] is True, out
        assert unassigned_status(br_ws, h) == "open"

    def test_r20_m11_a_reviewed_close_is_imported_not_put_back(self, br_ws, agent):
        h, _ = make_held(br_ws, 1)
        tamper(br_ws, h, status="closed", closed_at=LATER)
        digest, _ = first_refusal(h)
        out = accept([h], digest)
        assert out["results"][0]["ok"] is True, out
        assert held(br_ws, h)[1] == "closed"

    def test_r20_m12_the_village_only_opens_the_real_database_read_only(self, br_ws, agent, monkeypatch):
        h, _ = make_held(br_ws, 1)
        real_db = os.path.realpath(str(br_ws / ".beads" / "beads.db"))
        opened = []
        real = cb.sqlite3.connect

        def spy(target, *a, **k):
            opened.append(str(target))
            return real(target, *a, **k)

        monkeypatch.setattr(cb.sqlite3, "connect", spy)
        tamper(br_ws, h, title="peer edit")
        assert call(mt.tool_sync)["results"][0]["ok"] is True
        mine = [t for t in opened if real_db.replace(" ", "%20") in t or real_db in t]
        assert mine, opened
        assert all(t.startswith("file:") and t.endswith("?mode=ro") for t in mine), mine

    def test_r20_m14_a_trial_that_times_out_refuses_and_says_so(self, br_ws, agent, monkeypatch):
        h, _ = make_held(br_ws, 1)
        tamper(br_ws, h, assignee="agent-new")
        real = cb.subprocess.run

        def slow(cmd, *a, **k):
            if "--import-only" in cmd and (k.get("env") or {}).get("BEADS_JSONL"):
                raise subprocess.TimeoutExpired(cmd, 1)
            return real(cmd, *a, **k)

        monkeypatch.setattr(cb.subprocess, "run", slow)
        step = refused(call(mt.tool_sync))
        assert "timed out" in step["err"] and "Nothing was imported" in step["err"], step
        monkeypatch.undo()
        still_held(br_ws, h)


# ============================================================ R20 break review (R20-break.md): P3-1..P3-7


def flat(*p):
    return " ".join(doc(*p).split())


class TestBreakReviewDocsAndHints:
    def test_b1_the_sync_conflict_hint_names_the_digest(self):
        assert "digest" in cb.SYNC_HINT and "accept=[ids]" in cb.SYNC_HINT

    def test_b2_the_docs_say_the_digest_is_compared_when_a_claimed_issue_would_change(self):
        for f in (("AGENTS.md",), ("docs", "THREAT-MODEL.md")):
            assert "digest is not compared" in flat(*f), f
        for text in (flat("AGENTS-LITE.md"), flat("README.md"), TOOLS["sync"]["desc"]):
            assert "if a claimed issue would change" in text
        assert "a file that changed since is refused" not in flat("AGENTS-LITE.md") + flat("README.md")
        assert '"digest":"<64 hex>"' in doc("AGENTS.md")  # the refusal shape

    def test_b3_the_docs_say_which_files_the_digest_covers(self):
        for f in (("AGENTS.md",), ("docs", "THREAT-MODEL.md")):
            assert "jsonl_export" in flat(*f) and "history" in flat(*f), f

    def test_b4_a_redirected_worktree_without_a_database_is_told_to_init_in_the_main_checkout(self, ws, agent, monkeypatch):
        b = backend(ws, "agent-reviewer")
        monkeypatch.setattr(BeadsBackend, "redirected", lambda self: True)
        monkeypatch.setattr(BeadsBackend, "has_db", lambda self: False)
        monkeypatch.setattr(BeadsBackend, "workspace_error", lambda self: None)
        refusal, proc = b.run_import()
        assert proc is None and "main checkout" in refusal["error"], refusal

    def test_b5_b6_b7_the_changelog_facts(self):
        log = flat("CHANGELOG.md")
        assert "at most 50 rows per call" in log  # ls caps what it returns
        assert "25-30k" not in log
        assert "`issue_prefix` or `prefix`" in log and "`sync.history_enabled` or `no_history`" in log
        from beads_village import br_settings

        msg = br_settings.project_config_error(["lock_timeout"])
        assert "(or prefix)" in msg and "(or no_history)" in msg
