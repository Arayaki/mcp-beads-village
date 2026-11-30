"""Round 8: reverify.md P3-1..P3-6.

Each test names its finding. Tests that need `br` or `git` skip without them.
"""

import asyncio
import json
import os
import random
import shutil
import subprocess
import tempfile
import time
from unittest.mock import AsyncMock, patch

import pytest

from beads_village import helpers
from beads_village import state as st
from beads_village.cli_backend import BeadsBackend
from beads_village.tools import issues as issues_tools
from beads_village.tools import lifecycle as lc
from beads_village.tools import maintenance as mt
from beads_village.tools import reservations as res

from .conftest import _scratch_root
from .test_sec_r6 import backend, forge, make_issue, needs_br, reserve, reserve_text, sh_br, show

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def run(coro):
    return asyncio.run(coro)


# ============================================================ P3-1: whole-workspace lock, structural rule


class TestWholeWorkspaceStructural:
    @pytest.mark.parametrize(
        "p",
        [
            # the four shapes of reverify.md
            "**/[a-z]*", "**/*.*", "**[/]*", "**\u200b",
            # kin: a wildcard first segment that reaches into every top-level directory
            "**/x.py", "**/*.py", "*/*/*/*", "**|", "[!x]**", "**/[!x]", "?/x", "a*/b", "*/x.md",
            "[a-z]/**", "*/**/*", "**?", "{**}",
            # the earlier syntactic ones
            ".", "**", "**/*", "./**", "*/**", "**/**", "?**",
        ],
    )
    def test_p31_a_pattern_that_can_start_anywhere_is_refused_with_a_hint(self, ws, agent, p):
        out = reserve([p], ttl=60)
        assert out["granted"] == []
        err = json.dumps(out["errors"])
        assert "whole workspace" in err and "directory" in err  # the hint names what to do
        assert res.get_active_reservations() == []

    @pytest.mark.parametrize(
        "p",
        ["src", "src/**", "src/**/*.py", "*.md", "*", "docs/**/*.md", "a/b/c.py", ".github/**", "src/*/x.py",
         "[a-z]*", "src/**/[a-z]*", "README.md", "src*"],
    )
    def test_p31_real_work_is_still_lockable(self, ws, agent, p):
        assert reserve([p], ttl=60)["granted"] == [p]

    def test_p31_no_allowed_pattern_blocks_a_path_in_another_directory(self, ws, agent):
        """The property behind the rule: whatever the rule lets through starts at a literal
        directory, or is one top-level segment, so it never touches deep paths elsewhere."""
        rnd = random.Random(8)
        toks = ["*", "**", "?", "[a-z]", "[!x]", "/", "/", "a", "src", ".", "x.py", "\u200b", "[/]", "|", "**/", "*/"]
        probes = ["zzq/deep/f.py", "zzr/x/y/z.txt", "zzq/x"]
        allowed = 0
        for _ in range(4000):
            p = "".join(rnd.choice(toks) for _ in range(rnd.randint(1, 6)))
            try:
                n = helpers.normalize_path(p)
                res.validate_pattern(n)
            except ValueError:
                continue
            if res.covers_workspace(n):
                continue
            allowed += 1
            for probe in probes:
                assert not res.paths_overlap(n, probe), (p, n, probe)
        assert allowed > 200  # the generator does reach the allowed side

    @pytest.mark.parametrize("held", ["*", "*.md", "?", "[a-z]", "s*"])
    def test_p31_break_review_a_one_segment_glob_does_not_block_other_globs(self, ws, agent, monkeypatch, held):
        """R8 break P2-2: the glob-vs-glob test compared literal prefixes, and `*` has none."""
        assert reserve([held], ttl=60)["granted"] == [held]
        monkeypatch.setattr(res, "AGENT", "agent-bob")
        out = reserve(["src/**", "docs/**/*.md", "lib/*/x.py", "src/a.py"], ttl=60)
        assert out["conflicts"] == [] and len(out["granted"]) == 4

    def test_p31_break_review_two_one_segment_globs_still_conflict(self, ws, agent, monkeypatch):
        assert reserve(["*.md"], ttl=60)["granted"] == ["*.md"]
        monkeypatch.setattr(res, "AGENT", "agent-bob")
        assert reserve(["*.md"], ttl=60)["conflicts"]
        assert reserve(["src/*/x.py"], ttl=60)["granted"] == ["src/*/x.py"]
        assert reserve(["src/**"], ttl=60)["conflicts"] == []
        monkeypatch.setattr(res, "AGENT", "agent-carol")
        assert reserve(["src/a/*"], ttl=60)["conflicts"]  # two multi-segment globs: prefixes still compared

    @pytest.mark.parametrize("p", ["**", "**/*.py", "*/x", ".", "**/[a-z]*"])
    def test_p31_a_forged_lock_file_with_such_a_pattern_blocks_nobody(self, ws, agent, p):
        forge(ws, 0, "agent-mallory", path=p)
        assert res.get_active_reservations() == []
        assert reserve(["src/a.py"])["granted"] == ["src/a.py"]

    def test_p31_the_rule_is_on_the_normalized_pattern(self, ws, agent):
        (ws / "sub").mkdir()
        for p in ("sub/../**", "./**/x.py", "//**", "sub/../*/x", "./*/x"):
            assert reserve([p], ttl=60)["granted"] == [], p


# ============================================================ P3-2: sync import and the owner rule


def tamper(ws, iid, **fields):
    """Edit one row of the exported JSONL the way a hostile commit would (newer updated_at)."""
    p = ws / ".beads" / "issues.jsonl"
    rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    for r in rows:
        if r["id"] == iid:
            r.update({"updated_at": "2099-01-01T00:00:00Z", **fields})
    p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")


def flush(ws):
    assert sh_br(str(ws), "sync", "--flush-only", beads_dir=str(ws / ".beads")).returncode == 0


@pytest.fixture
def synced(br_ws):
    """agent-victim holds one issue, one issue is unowned, and the JSONL is exported."""
    v = backend(br_ws, "agent-victim")
    mine = make_issue(v, "victim work")
    assert "error" not in v.run("update", mine, "--claim")
    free = make_issue(v, "unowned")
    flush(br_ws)
    return br_ws, mine, free


def held(ws, iid):
    """(assignee, status) straight from the database: the JSONL is newer, so plain reads say SYNC_CONFLICT."""
    r = sh_br(str(ws), "show", iid, "--allow-stale", "--json", beads_dir=str(ws / ".beads"))
    rec = json.loads(r.stdout)
    rec = rec[0] if isinstance(rec, list) else rec
    return rec["assignee"], rec["status"]


def sync(**_):
    return json.loads(run(mt.tool_sync({})))


def imported(out):
    """The import step of a sync reply (the flush step may refuse for unrelated reasons)."""
    steps = [r for r in out["results"] if r.get("step") == "import" or "import" in str(r.get("cmd", ""))]
    assert len(steps) == 1, out
    return steps[0]


@needs_br
class TestSyncImportOwnerRule:
    def test_p32_import_cannot_hand_anothers_claim_to_someone_else(self, synced):
        ws, mine, _ = synced
        tamper(ws, mine, assignee="agent-attacker")
        out = sync()
        assert imported(out)["ok"] is False and mine in json.dumps(out)
        assert held(ws, mine) == ("agent-victim", "in_progress")

    def test_p32_import_cannot_reopen_or_close_anothers_claim(self, synced):
        ws, mine, _ = synced
        tamper(ws, mine, status="open", assignee=None)
        out = sync()
        assert imported(out)["ok"] is False and mine in json.dumps(out)
        assert held(ws, mine) == ("agent-victim", "in_progress")

    def test_p32_the_refusal_names_every_changed_id_and_the_manual_command(self, synced):
        ws, mine, _ = synced
        v = backend(ws, "agent-victim")
        second = make_issue(v, "second")
        assert "error" not in v.run("update", second, "--claim")
        flush(ws)
        tamper(ws, mine, assignee="x1")
        tamper(ws, second, assignee="x2")
        text = json.dumps(sync())
        assert mine in text and second in text and "br sync --import-only" in text

    def test_p32_a_change_that_leaves_owner_and_status_alone_still_imports(self, synced):
        ws, mine, free = synced
        tamper(ws, mine, title="renamed by a teammate")
        tamper(ws, free, title="renamed too", assignee="agent-new")  # unassigned: no claim to protect
        out = sync()
        assert imported(out)["ok"] is True, out
        assert show(ws, mine)["title"] == "renamed by a teammate"
        assert show(ws, free)["title"] == "renamed too"

    def test_p32_an_older_jsonl_row_is_not_an_import(self, synced):
        """br keeps the newer DB row, so an old forged-looking row changes nothing and is no refusal."""
        ws, mine, _ = synced
        tamper(ws, mine, assignee="agent-attacker", updated_at="2000-01-01T00:00:00Z")
        assert imported(sync())["ok"] is True
        assert show(ws, mine)["assignee"] == "agent-victim"

    @pytest.mark.parametrize("how", ["long_fraction", "padded", "zone_name", "leap_second", "one_ns_more"])
    def test_p32_break_review_odd_timestamps_cannot_hide_a_change(self, synced, how):
        """R8 break P1-1: br reads these timestamps as newer, Python's parser did not. The guard
        now trusts br's own plan for which rows it writes."""
        ws, mine, _ = synced
        p = ws / ".beads" / "issues.jsonl"
        row = next(json.loads(line) for line in p.read_text().splitlines() if json.loads(line)["id"] == mine)
        stamp = {
            "long_fraction": "2099-01-01T00:00:00." + "0" * 70 + "Z",
            "padded": " " * 60 + "2099-01-01T00:00:00Z",
            "zone_name": "2099-01-01T00:00:00 UTC",
            "leap_second": "2099-01-01T23:59:60Z",
            "one_ns_more": row["updated_at"][:-2] + str((int(row["updated_at"][-2]) + 1) % 10) + "Z",
        }[how]
        tamper(ws, mine, assignee="agent-attacker", updated_at=stamp)
        out = sync()
        assert held(ws, mine)[0] == "agent-victim", (how, out)

    def test_p32_when_the_plan_preview_is_cut_every_row_is_compared(self, synced, monkeypatch):
        """More than 50 updated rows: br lists 50 ids, so the guard compares every row."""
        ws, mine, _ = synced
        v = backend(ws, "agent-victim")
        for i in range(55):
            make_issue(v, f"bulk {i}")
        flush(ws)
        p = ws / ".beads" / "issues.jsonl"
        rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
        for r in rows:
            r["updated_at"] = "2099-01-01T00:00:00Z"
            if r["id"] == mine:
                r["assignee"] = "agent-attacker"
        p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        out = sync()
        assert imported(out)["ok"] is False and mine in json.dumps(out)
        assert held(ws, mine)[0] == "agent-victim"

    def test_p32_the_other_import_path_is_guarded_too(self, synced):
        ws, mine, _ = synced
        tamper(ws, mine, assignee="agent-attacker")
        out = backend(ws, "agent-test").do_sync()
        assert held(ws, mine)[0] == "agent-victim"
        assert any(r.get("ok") is False and mine in json.dumps(r) for r in out["results"])

    def test_p32_import_of_a_clean_jsonl_works(self, synced):
        assert imported(sync())["ok"] is True


# ============================================================ P3-3: .beads/redirect between worktrees of one repo


def git(cwd, *args):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    r = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout.strip()


def new_repo(path):
    os.makedirs(path)
    git(path, "init", "-q", "-b", "main")
    git(path, "commit", "-q", "--allow-empty", "-m", "x")
    return path


@pytest.fixture
def tree(agent, monkeypatch):
    """A git repo `main` with a real br database, a linked worktree `wt`, an unrelated repo `other`."""
    monkeypatch.delenv("BEADS_DIR", raising=False)
    root = os.path.realpath(tempfile.mkdtemp(prefix="bv-wt-", dir=_scratch_root()))
    main = new_repo(os.path.join(root, "main"))
    wt = os.path.join(root, "wt")
    git(main, "worktree", "add", "-q", "-b", "wtb", wt)
    other = new_repo(os.path.join(root, "other"))
    for d in (main, other):
        assert sh_br(d, "init", "--prefix", "p").returncode == 0
    assert sh_br(other, "create", "SECRET-OTHER", "--json").returncode == 0
    os.makedirs(os.path.join(wt, ".beads"), exist_ok=True)
    monkeypatch.setattr(st, "WS", wt)
    yield type("Tree", (), {"root": root, "main": main, "wt": wt, "other": other})
    shutil.rmtree(root, ignore_errors=True)


def set_redirect(t, target):
    with open(os.path.join(t.wt, ".beads", "redirect"), "w") as f:
        f.write(target + "\n")


def titles_of(ws):
    out = backend(ws, "reader").run("list")
    return sorted(i["title"] for i in out) if isinstance(out, list) else out


@needs_br
@needs_git
class TestRedirectBetweenWorktrees:
    @pytest.mark.parametrize("how", ["absolute", "relative"])
    def test_p33_a_worktree_may_share_the_main_checkouts_database(self, tree, how):
        set_redirect(tree, os.path.join(tree.main, ".beads") if how == "absolute" else "../../main/.beads")
        b = backend(tree.wt, "agent-a")
        assert b.workspace_error() is None
        assert f"--db={tree.main}/.beads/beads.db" in b.build_cmd("list")  # forced --db = the resolved target
        out = b.run("create", "from the worktree", "-t", "task")
        assert out.get("id"), out
        assert titles_of(tree.main) == ["from the worktree"]  # the one shared database
        assert not os.path.exists(os.path.join(tree.wt, ".beads", "beads.db"))

    def test_p33_the_main_checkout_may_point_at_a_worktree_too(self, tree):
        with open(os.path.join(tree.main, ".beads", "redirect"), "w") as f:
            f.write(os.path.join(tree.wt, ".beads") + "\n")
        os.makedirs(os.path.join(tree.wt, ".beads"), exist_ok=True)
        assert backend(tree.main).workspace_error() is None

    def test_p33_the_owner_lock_is_one_per_database_not_per_worktree(self, tree):
        set_redirect(tree, os.path.join(tree.main, ".beads"))
        assert backend(tree.wt)._owner_lock_path() == backend(tree.main)._owner_lock_path()

    def test_p33_the_owner_rule_holds_across_worktrees(self, tree):
        set_redirect(tree, os.path.join(tree.main, ".beads"))
        mine = make_issue(backend(tree.main, "agent-victim"), "v")
        assert "error" not in backend(tree.main, "agent-victim").run("update", mine, "--claim")
        out = backend(tree.wt, "agent-attacker").run("update", mine, "--add-label", "x")
        assert out.get("code") == "NOT_OWNER"

    def test_p33_an_empty_redirect_is_no_redirect(self, tree):
        set_redirect(tree, "")
        b = backend(tree.wt)
        assert b.workspace_error() is None
        assert f"--db={tree.wt}/.beads/beads.db" in b.build_cmd("list")

    @pytest.mark.parametrize("what", ["unrelated_repo", "not_a_repo", "symlink_in_path", "not_named_beads",
                                      "chain", "missing", "forged_git_file", "own_git_dir", "target_symlink",
                                      "garbage"])
    def test_p33_every_other_redirect_is_refused_with_a_hint(self, tree, what):
        victim = os.path.join(tree.other, ".beads")
        if what == "unrelated_repo":
            set_redirect(tree, victim)
        elif what == "not_a_repo":
            d = os.path.join(tree.root, "plain")
            os.makedirs(os.path.join(d, ".beads"))
            set_redirect(tree, os.path.join(d, ".beads"))
        elif what == "symlink_in_path":
            os.symlink(tree.main, os.path.join(tree.root, "link"))
            set_redirect(tree, os.path.join(tree.root, "link", ".beads"))
        elif what == "not_named_beads":
            set_redirect(tree, tree.main)
        elif what == "chain":
            with open(os.path.join(tree.main, ".beads", "redirect"), "w") as f:
                f.write(victim + "\n")
            set_redirect(tree, os.path.join(tree.main, ".beads"))
        elif what == "missing":
            set_redirect(tree, os.path.join(tree.root, "nowhere", ".beads"))
        elif what == "forged_git_file":
            # A hostile workspace says it is a worktree of the victim's repo. The victim's own
            # .git/worktrees/<name>/gitdir does not point back at it, so it is not one.
            forged = os.path.join(tree.root, "forged")
            os.makedirs(os.path.join(forged, ".beads"))
            gitdir = os.path.join(tree.other, ".git")
            with open(os.path.join(forged, ".git"), "w") as f:
                f.write(f"gitdir: {gitdir}\n")
            monkey_ws = forged
            with open(os.path.join(forged, ".beads", "redirect"), "w") as f:
                f.write(victim + "\n")
            b = backend(monkey_ws)
            err = b.workspace_error()
            assert err and "BEADS_DIR" in err
            return
        elif what == "own_git_dir":
            # A hostile workspace with its own .git directory: its common dir is not the victim's.
            hostile = new_repo(os.path.join(tree.root, "hostile"))
            os.makedirs(os.path.join(hostile, ".beads"))
            with open(os.path.join(hostile, ".beads", "redirect"), "w") as f:
                f.write(victim + "\n")
            err = backend(hostile).workspace_error()
            assert err and "BEADS_DIR" in err
            return
        elif what == "target_symlink":
            real = os.path.join(tree.root, "real-beads")
            os.makedirs(real)
            os.symlink(real, os.path.join(tree.main, ".beads-link"))
            set_redirect(tree, os.path.join(tree.main, ".beads-link"))
        elif what == "garbage":
            with open(os.path.join(tree.wt, ".beads", "redirect"), "wb") as f:
                f.write(b"\xff\xfe\x00" + b"a" * 10)
        b = backend(tree.wt, "agent-a")
        for args in (("list",), ("create", "PLANTED", "-t", "task")):
            out = b.run(*args)
            assert out.get("code") == "UNSAFE_WORKSPACE", (what, out)
            assert "BEADS_DIR" in out["error"] and "redirect" in out["error"]
        assert [i["title"] for i in json.loads(sh_br(tree.other, "list", "--json").stdout)["issues"]] == ["SECRET-OTHER"]

    def test_p33_a_redirect_that_is_itself_a_symlink_is_refused(self, tree):
        real = os.path.join(tree.root, "r.txt")
        with open(real, "w") as f:
            f.write(os.path.join(tree.main, ".beads") + "\n")
        os.symlink(real, os.path.join(tree.wt, ".beads", "redirect"))
        assert "BEADS_DIR" in (backend(tree.wt).workspace_error() or "")

    def test_p33_a_database_symlink_in_the_target_is_refused(self, tree):
        set_redirect(tree, os.path.join(tree.main, ".beads"))
        db = os.path.join(tree.main, ".beads", "beads.db")
        os.rename(db, db + ".real")
        os.symlink(db + ".real", db)
        assert "symlink" in (backend(tree.wt).workspace_error() or "")


# ============================================================ P3-4: a flood of forged live locks can be cleared


def age(ws, seconds):
    t = time.time() - seconds
    for f in (ws / ".reservations").glob("*.json"):
        os.utime(f, (t, t))


def register(name):
    from beads_village.agent_registry import AgentInfo, get_registry

    assert get_registry(st.WS).register(AgentInfo(agent_id=name, team=st.TEAM, role=None, workspace=st.WS, is_leader=False))


def files(ws):
    return len(list((ws / ".reservations").glob("*.json")))


class TestForgedLiveFlood:
    @pytest.fixture(autouse=True)
    def _small(self, monkeypatch):
        monkeypatch.setattr(res, "MAX_LOCK_FILES", 20)

    def test_p34_old_locks_of_agents_nobody_has_seen_do_not_close_the_directory(self, ws, agent):
        register(agent)
        for i in range(30):
            forge(ws, i, f"zz{i % 3}", ttl=3000)  # live by their own claim, forged ids
        age(ws, 11 * 60)
        assert reserve(["a.py"])["granted"] == ["a.py"]
        assert files(ws) == 1

    def test_p34_the_same_flood_when_young_still_fails_closed(self, ws, agent):
        register(agent)
        for i in range(30):
            forge(ws, i, "zz0", ttl=3000)
        age(ws, 5 * 60)
        assert "zz0 (30 files)" in reserve_text(["a.py"])
        assert files(ws) == 30

    def test_p34_locks_of_a_registered_online_agent_are_never_removed(self, ws, agent):
        register(agent)
        register("agent-real")
        for i in range(30):
            forge(ws, i, "agent-real", ttl=3000)
        age(ws, 30 * 60)
        assert "agent-real (30 files)" in reserve_text(["a.py"])
        assert files(ws) == 30

    def test_p34_without_a_working_registry_nothing_extra_is_removed(self, ws, agent):
        """We are not in the registry, so it cannot vouch for anyone: the old behaviour stays."""
        for i in range(30):
            forge(ws, i, "zz0", ttl=3000)
        age(ws, 30 * 60)
        assert "zz0 (30 files)" in reserve_text(["a.py"])

    def test_p34_break_review_unusable_files_are_cleared_in_a_flood_too(self, ws, agent):
        register(agent)
        d = ws / ".reservations"
        d.mkdir()
        for i in range(30):
            (d / f"{helpers.path_hash(f'junk{i}')}.json").write_text("{}")
        age(ws, 11 * 60)
        assert reserve(["a.py"])["granted"] == ["a.py"]

    def test_p34_break_review_a_flood_of_forged_whole_workspace_locks_is_cleared(self, ws, agent):
        register(agent)
        for i in range(30):
            forge(ws, i, "zz0", ttl=3000, path="**")
        age(ws, 11 * 60)
        assert reserve(["a.py"])["granted"] == ["a.py"]

    def test_p34_break_review_a_quiet_but_known_agent_keeps_its_lock_in_a_flood(self, ws, agent):
        """Seen 10 minutes ago, lock 11 minutes old: not online, but no lock outlives an hour."""
        from beads_village.agent_registry import get_registry

        register(agent)
        register("agent-quiet")
        f = get_registry(st.WS)._dir() + "/agent-quiet.json"
        t = time.time() - 600
        os.utime(f, (t, t))
        forge(ws, 99, "agent-quiet", ttl=3000, path="keep.py")
        for i in range(30):
            forge(ws, i, "zz0", ttl=3000)
        age(ws, 11 * 60)
        assert reserve(["a.py"])["granted"] == ["a.py"]
        assert [r["path"] for r in res.get_active_reservations() if r["agent"] == "agent-quiet"] == ["keep.py"]

    def test_p34_cleanup_also_clears_it(self, ws, agent):
        register(agent)
        for i in range(30):
            forge(ws, i, "zz1", ttl=3000)
        age(ws, 11 * 60)
        assert res.cleanup_expired_reservations() == 30
        assert files(ws) == 0

    def test_p34_a_directory_that_is_not_flooded_is_left_alone(self, ws, agent):
        """The orphan rule only applies to a flood: one old lock of an unknown agent stays."""
        register(agent)
        forge(ws, 0, "zz1", ttl=3000)
        age(ws, 20 * 60)
        assert res.cleanup_expired_reservations() == 0
        assert files(ws) == 1

    def test_p34_the_error_no_longer_promises_that_forged_holders_can_release(self, ws, agent):
        register(agent)
        for i in range(30):
            forge(ws, i, "zz0", ttl=3000)
        assert "10 minutes" in reserve_text(["a.py"])


# ============================================================ P3-5: the br test helper never walks up


class TestHermeticHelper:
    def test_p35_sh_br_pins_the_database_on_every_call(self, tmp_path):
        seen = []

        def fake(argv, **kw):
            seen.append((argv, kw["env"]))
            return subprocess.CompletedProcess(argv, 0, "", "")

        with patch("subprocess.run", fake):
            sh_br(str(tmp_path), "init", "--prefix", "x")
            sh_br(str(tmp_path), "list", "--json", beads_dir=str(tmp_path / "e" / ".beads"))
        assert f"--db={tmp_path}/.beads/beads.db" in seen[0][0]
        assert f"--db={tmp_path}/e/.beads/beads.db" in seen[1][0]
        assert all("BEADS_DIR" not in env for _, env in seen[:1])

    def test_p35_the_scratch_root_never_has_a_beads_directory_above_it(self):
        d = os.path.realpath(_scratch_root())
        while True:
            assert not os.path.isdir(os.path.join(d, ".beads")), d
            if os.path.dirname(d) == d:
                break
            d = os.path.dirname(d)


# ============================================================ P3-6: the UNSAFE_WORKSPACE hint names the real fix


@pytest.fixture
def hostile(ws, monkeypatch):
    monkeypatch.delenv("BEADS_DIR", raising=False)
    os.makedirs(ws / ".beads")
    (ws / ".beads" / "redirect").write_text("/nowhere/.beads\n")
    return ws


class TestUnsafeWorkspaceHint:
    def test_p36_init_names_beads_dir_not_the_install_line(self, hostile, agent):
        out = json.loads(run(lc.tool_init({})))
        assert "UNSAFE" in json.dumps(out) or "redirect" in out["error"]
        assert "BEADS_DIR" in out["hint"] and "cargo" not in out["hint"] and "Install br" not in out["hint"]

    def test_p36_add_and_claim_and_done_name_it_too(self, hostile, agent):
        for tool, args in ((issues_tools.tool_add, {"title": "x", "desc": "d"}), (lc.tool_claim, {}),
                           (lc.tool_done, {"id": "p-1"})):
            out = json.loads(run(tool(args)))
            assert "BEADS_DIR" in out.get("hint", ""), (tool.__name__, out)

    def test_p36_break_review_every_tool_names_beads_dir(self, hostile, agent):
        from beads_village.tools import coordination as co

        calls = [(issues_tools.tool_ls, {}), (issues_tools.tool_ls, {"status": "ready"}),
                 (issues_tools.tool_show, {"id": "p-1"}), (issues_tools.tool_update, {"id": "p-1", "note": "x"}),
                 (co.tool_reclaim, {}), (co.tool_reclaim, {"id": "p-1"}), (mt.tool_doctor, {}), (mt.tool_sync, {}),
                 (mt.tool_status, {})]
        for tool, args in calls:
            out = json.loads(run(tool(args)))
            assert "BEADS_DIR" in out.get("hint", ""), (tool.__name__, args, out)

    def test_p36_a_missing_br_still_gets_the_install_hint(self, ws, agent):
        with patch("beads_village.tools.lifecycle.br", new=AsyncMock(return_value={"error": "br CLI not found. x"})):
            out = json.loads(run(lc.tool_init({})))
        assert "cargo install" in out["hint"]

    def test_p36_any_other_init_failure_gets_no_install_hint(self, ws, agent):
        with patch("beads_village.tools.lifecycle.br", new=AsyncMock(return_value={"error": "disk full"})):
            out = json.loads(run(lc.tool_init({})))
        assert out["error"] == "disk full" and "cargo" not in out["hint"]

