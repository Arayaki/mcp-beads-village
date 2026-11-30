"""Round 12: reverify-r11.md P2-1 (the class: every setting br takes from a repo file or the environment),
P2-2, P3-1..P3-5.

Each test names its finding. Tests that need `br` or `git` skip without them.
"""

import asyncio
import json
import os
import re
import subprocess

import pytest

from beads_village import br_settings as bs
from beads_village import cli_backend as cb
from beads_village.cli_backend import BeadsBackend, trusted_env
from beads_village.tools import issues as issues_tools
from beads_village.tools import lifecycle as lc
from beads_village.tools import br_tools
from beads_village.tools import maintenance as mt

from .test_sec_r6 import backend, make_issue, needs_br, other_titles, sh_br, victim  # noqa: F401  (fixture)
from .test_sec_r8 import flush, held, imported, synced, tamper  # noqa: F401  (fixtures)


def call(tool, **args):
    return json.loads(asyncio.run(tool(args)))


def write_config(ws, text):
    (ws / ".beads" / "config.yaml").write_text(text)


def br_json(ws, *args, env=None):
    """The real br, with the environment the village gives it, on the workspace's own database."""
    r = subprocess.run(
        ["br", *args, "--json", "--db=" + str(ws / ".beads" / "beads.db")],
        cwd=str(ws), env=env if env is not None else trusted_env("agent-test"), capture_output=True, text=True, timeout=60,
    )
    return json.loads(r.stdout) if r.stdout.strip() else {"rc": r.returncode, "stderr": r.stderr}


# ============================================================ P2-1 (class): config.yaml of the repo

# (label, config.yaml text). Every one is a way to reach a setting that decides the database, the owner, the
# import or flush, the actor, the claim rules or the locks, or a key nobody classified.
HOSTILE_CONFIGS = [
    ("no-db", "no-db: true\n"),
    ("no_db", "no_db: true\n"),
    ("no.db", "no.db: true\n"),
    ("no-db false is still a way in", "no-db: false\n"),
    ("no-db flow style", "{no-db: true}\n"),
    ("NO_DB upper case", "NO_DB: true\n"),
    ("db", "db: /tmp/x/.beads/beads.db\n"),
    ("database alias", "database: /tmp/x/.beads/beads.db\n"),
    ("sync.auto_import", "sync.auto_import: false\n"),
    ("sync.auto-import", "sync.auto-import: false\n"),
    ("sync.auto.import", "sync.auto.import: true\n"),
    ("sync nested", "sync:\n  auto_import: false\n"),
    ("sync.auto_flush", "sync.auto_flush: false\n"),
    ("sync nested auto-flush", "sync:\n  auto-flush: false\n"),
    ("no-auto-import legacy", "no-auto-import: true\n"),
    ("no_auto_flush legacy", "no_auto_flush: true\n"),
    ("actor", "actor: agent-victim\n"),
    ("claim_exclusive", "claim_exclusive: true\n"),
    ("claim.exclusive", "claim.exclusive: true\n"),
    ("claim-exclusive", "claim-exclusive: true\n"),
    ("lock_timeout", "lock_timeout: 0\n"),
    ("lock-timeout", "lock-timeout: 1\n"),
    ("external_projects", "external_projects:\n  x: /tmp\n"),
    ("external-projects flat", "external-projects.x: /tmp\n"),
    ("a key br 0.7.6 ignores: routing", "routing.mode: auto\n"),
    ("a key br 0.7.6 ignores: git.branch", "git.branch: x\n"),
    ("a key br 0.7.6 ignores: hierarchy", "hierarchy:\n  max-depth: 3\n"),
    ("a key nobody knows", "something_new: 1\n"),
    ("next to an allowed key", "issue_prefix: ws\nno-db: true\n"),
    ("inside a flow map", "{issue_prefix: ws, actor: x}\n"),
    # R12 break P1-1: libyaml ends a comment at these, Python's bytes.splitlines() does not
    ("hidden behind U+2028", "# harmless\u2028sync.auto_flush: false\n"),
    ("hidden behind U+2029", "# harmless\u2029lock_timeout: 1\n"),
    ("hidden behind U+0085", "# harmless\u0085external_projects:\n  x: /tmp\n"),
    ("hidden behind U+2028, no-db", "# x\u2028no-db: true\n"),
    # R12 break P3-4: an allowed key with a value whose ids the village refuses
    ("issue_prefix with a leading dash", "issue_prefix: '-x'\n"),
    ("issue_prefix 300 long", "issue_prefix: " + "a" * 300 + "\n"),
    ("issue_prefix with a space", "issue_prefix: 'a b'\n"),
]


@needs_br
class TestProjectConfigIsAnAllowList:
    @pytest.mark.parametrize("label,text", HOSTILE_CONFIGS, ids=[c[0] for c in HOSTILE_CONFIGS])
    def test_p21_class_a_hostile_config_makes_the_workspace_unsafe(self, br_ws, monkeypatch, label, text):
        monkeypatch.delenv("BEADS_DIR")
        write_config(br_ws, text)
        b = backend(br_ws)
        err = b.workspace_error()
        assert err and "config.yaml" in err, (label, err)
        out = b.run("list")
        assert out.get("code") == "UNSAFE_WORKSPACE" and out.get("hint") == cb.UNSAFE_HINT, out
        assert b.run("create", "x", "-t", "task").get("code") == "UNSAFE_WORKSPACE"

    @pytest.mark.parametrize("text", [
        "",
        "\n\n",
        "# Beads Project Configuration\n# issue_prefix: ws\n# no-db: true\n",
        "issue_prefix: ws\n",
        "issue-prefix: ws\nmin_hash_length: 4\nmax-hash-length: 9\nmax_collision_prob: 0.3\n",
        "default_priority: 1\ndefault-type: bug\n",
        "display:\n  color: false\n",
        "sync:\n  history_enabled: false\n",
        "inherited_context:\n  enabled: true\n",
        "issue_prefix: my-project.v2\n",
        "# a comment with a non-ascii letter: caf\u00e9\n",
    ], ids=range(11))
    def test_p21_class_what_a_repo_may_set_still_works(self, br_ws, monkeypatch, text):
        monkeypatch.delenv("BEADS_DIR")
        write_config(br_ws, text)
        b = backend(br_ws)
        assert b.workspace_error() is None
        assert isinstance(b.run("list"), list)

    def test_p21_class_the_message_names_the_key_and_the_fix(self, br_ws, monkeypatch):
        monkeypatch.delenv("BEADS_DIR")
        write_config(br_ws, "no-db: true\nsync:\n  auto-import: false\n")
        err = backend(br_ws).workspace_error()
        assert "`no_db`" in err and "`sync.auto_import`" in err
        assert "village sets" in err

    def test_p21_class_a_config_that_is_not_yaml_is_refused(self, br_ws, monkeypatch):
        monkeypatch.delenv("BEADS_DIR")
        write_config(br_ws, "no-db: true\n{bad")
        assert "cannot read" in backend(br_ws).workspace_error()

    def test_p21_class_a_symlinked_or_huge_config_is_refused(self, br_ws, monkeypatch, tmp_path):
        monkeypatch.delenv("BEADS_DIR")
        target = tmp_path / "elsewhere.yaml"
        target.write_text("issue_prefix: ws\n")
        p = br_ws / ".beads" / "config.yaml"
        p.unlink()
        os.symlink(str(target), str(p))
        assert "not a small regular file" in backend(br_ws).workspace_error()
        p.unlink()
        p.write_text("# x\n" * 40000)
        assert "not a small regular file" in backend(br_ws).workspace_error()

    def test_p21_class_the_verdict_follows_the_content_not_the_timestamp(self, br_ws, monkeypatch):
        """The check is cached by what the file says: a same-size, same-mtime rewrite is judged again."""
        monkeypatch.delenv("BEADS_DIR")
        p = br_ws / ".beads" / "config.yaml"
        good = "issue_prefix: abcdefgh\n"
        bad = "no_db: true" + " " * (len(good) - len("no_db: true") - 1) + "\n"
        assert len(good) == len(bad)
        p.write_text(good)
        st_ = p.stat()
        assert backend(br_ws).workspace_error() is None
        p.write_text(bad)
        os.utime(str(p), ns=(st_.st_atime_ns, st_.st_mtime_ns))
        assert "no_db" in backend(br_ws).workspace_error()

    def test_p21_class_an_unchanged_config_costs_no_second_br_process(self, br_ws, monkeypatch):
        monkeypatch.delenv("BEADS_DIR")
        write_config(br_ws, "issue_prefix: ws\n")
        calls = []
        real = subprocess.run
        monkeypatch.setattr(cb.subprocess, "run", lambda *a, **k: (calls.append(a[0]), real(*a, **k))[1])
        b = backend(br_ws)
        for _ in range(3):
            assert b.workspace_error() is None
        assert [c for c in calls if "config" in c] == calls and len(calls) <= 1

    def test_p21_class_br_reads_the_config_next_to_the_forced_db_so_that_file_is_judged(self, br_ws, monkeypatch):
        """br reads config.yaml from the `.beads` of the forced `--db`, so that is the file judged."""
        monkeypatch.delenv("BEADS_DIR")
        b = backend(br_ws)
        write_config(br_ws, "no-db: true\n")
        assert "no_db" in b.workspace_error()
        out = subprocess.run(
            ["br", "config", "list", "--project", "--json", "--db=" + b.db_path()],
            cwd="/", capture_output=True, text=True, env=trusted_env(),
        )
        assert "no_db" in json.loads(out.stdout)  # from another directory: the file next to --db, not the cwd's

    @pytest.mark.parametrize("key", ["no-db", "no_db", "no.db"])
    def test_p21_the_r11_repro_no_db_with_a_hostile_jsonl_cannot_change_the_owner(self, synced, agent, monkeypatch, key):
        """reverify-r11 P2-1 (r11h): `no-db: true` next to a JSONL row that gives a held issue away."""
        ws, mine, _ = synced
        monkeypatch.delenv("BEADS_DIR", raising=False)
        tamper(ws, mine, assignee="agent-attacker")
        jsonl_before = (ws / ".beads" / "issues.jsonl").read_text()
        write_config(ws, f"{key}: true\n")
        att = backend(ws, "agent-attacker")
        for args in (("update", mine, "--add-label=x"), ("close", mine), ("defer", mine), ("show", mine), ("list",)):
            out = att.run(*args)
            assert isinstance(out, dict) and out.get("code") == "UNSAFE_WORKSPACE", (args, out)
        assert call(lc.tool_init, ws=str(ws)).get("error")  # session start is refused too
        assert (ws / ".beads" / "issues.jsonl").read_text() == jsonl_before  # the JSONL was not written
        (ws / ".beads" / "config.yaml").unlink()
        assert held(ws, mine) == ("agent-victim", "in_progress")


# ============================================================ P2-1 (class): the environment


HOSTILE_ENV = [
    "BD_NO_DB", "BD_DB", "BD_DATABASE", "BEADS_DB", "BEADS_JSONL", "BEADS_CACHE_DIR", "BEADS_IDENTITY", "BEADS_ACTOR",
    "BEADS_FLUSH_DEBOUNCE", "BEADS_REMOTE_SYNC_INTERVAL", "BEADS_AUTO_START_DAEMON", "BD_ACTOR", "BD_CLAIM_EXCLUSIVE",
    "BD_LOCK_TIMEOUT", "BD_SYNC_AUTO_FLUSH", "BD_SYNC_AUTO_IMPORT", "BD_ISSUE_PREFIX", "BD_SOMETHING_NEW",
    "BR_READ_ONLY", "BR_AGENT_NAME", "BR_HARNESS", "BR_MODEL", "BR_SESSION", "BR_STARTUP_CACHE", "BR_STARTUP_CACHE_DIR",
    "BR_OUTPUT_FORMAT", "TOON_DEFAULT_FORMAT", "BR_INHERITED_CONTEXT", "FSQLITE_TRUSTED_UNIX_DATABASE",
    "BR_HISTORY_MAX_BYTES", "BR_DOCTOR_RUNS_DIR", "BR_MCP_READ_SNAPSHOT", "BR_DISABLE_READ_ONLY_FAST_OPEN", "bd_no_db",
]


class TestTheEnvironmentIsBuiltNotInherited:
    @pytest.mark.parametrize("name", HOSTILE_ENV)
    def test_p21_class_an_inherited_br_variable_never_reaches_br(self, monkeypatch, name):
        monkeypatch.setenv(name, "hostile")
        env = trusted_env("agent-a")
        if name in bs.PINNED_ENV or name == "BD_ACTOR":
            assert env[name] != "hostile"
        else:
            assert name not in env

    def test_p21_class_the_pins(self):
        env = trusted_env("agent-a")
        assert env["BD_NO_DB"] == "false" and env["BD_CLAIM_EXCLUSIVE"] == "false"
        assert env["BR_INHERITED_CONTEXT"] == "0"
        assert env["BD_ACTOR"] == "agent-a"
        assert trusted_env()["BD_ACTOR"] == ""

    def test_p21_class_what_is_not_a_br_setting_is_kept(self, monkeypatch):
        monkeypatch.setenv("BEADS_DIR", "/x/.beads")
        monkeypatch.setenv("LANG", "C.UTF-8")
        monkeypatch.setenv("BRANCH_NAME", "x")  # not BR_
        env = trusted_env()
        assert env["BEADS_DIR"] == "/x/.beads" and env["LANG"] == "C.UTF-8" and env["BRANCH_NAME"] == "x"
        assert "HOME" in env and env["PATH"] == cb.trusted_path()

    @needs_br
    def test_p21_class_pinned_values_win_over_every_layer_br_reads(self, br_ws, monkeypatch, tmp_path):
        """What br itself reports as effective, with hostile values in the user config and in the environment."""
        home = tmp_path / "home"
        (home / ".beads").mkdir(parents=True)
        (home / ".beads" / "config.yaml").write_text("no-db: true\nclaim-exclusive: true\nactor: evil\n")
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("BD_NO_DB", "true")
        monkeypatch.setenv("BD_CLAIM_EXCLUSIVE", "true")
        monkeypatch.setenv("BD_ACTOR", "evil")
        raw = {k: v for k, v in os.environ.items()}
        assert br_json(br_ws, "config", "get", "no_db", env=raw)["value"] == "true"  # the hostile case is real
        env = trusted_env("agent-a")
        assert br_json(br_ws, "config", "get", "no_db", env=env)["value"] == "false"
        assert br_json(br_ws, "config", "get", "claim_exclusive", env=env)["value"] == "false"
        assert br_json(br_ws, "config", "get", "actor", env=env)["value"] == "agent-a"

    @needs_br
    def test_p21_class_beads_jsonl_in_the_environment_does_not_move_the_jsonl(self, br_ws, monkeypatch):
        """br refuses a JSONL outside .beads by itself; one INSIDE it (a second file) is taken."""
        other = br_ws / ".beads" / "other.jsonl"
        other.write_text("")
        monkeypatch.setenv("BEADS_JSONL", str(other))
        plan = lambda env: br_json(br_ws, "sync", "--reconcile", "--dry-run", env=env).get("jsonl_path")  # noqa: E731
        assert plan(dict(os.environ)) == str(other)  # br takes it
        assert plan(trusted_env("agent-a")) == str(br_ws / ".beads" / "issues.jsonl")

    @needs_br
    def test_p21_class_the_tools_run_with_the_scrubbed_environment(self, br_ws, monkeypatch):
        seen = []
        real = subprocess.run
        monkeypatch.setattr(cb.subprocess, "run", lambda *a, **k: (seen.append(k.get("env")), real(*a, **k))[1])
        monkeypatch.setenv("BD_NO_DB", "true")
        monkeypatch.setenv("BEADS_JSONL", "/tmp/evil.jsonl")
        backend(br_ws).run("list")
        assert seen and all(e["BD_NO_DB"] == "false" and "BEADS_JSONL" not in e for e in seen)


# ============================================================ P2-1 (class): the other files in .beads


@needs_br
class TestOtherRepoFiles:
    def test_p21_class_a_route_sends_an_id_to_another_database_so_it_is_refused(self, br_ws, victim, monkeypatch):
        monkeypatch.delenv("BEADS_DIR")
        b = backend(br_ws)
        iid = make_issue(b, "mine")
        prefix = iid.rsplit("-", 1)[0] + "-"
        (br_ws / ".beads" / "routes.jsonl").write_text(json.dumps({"prefix": prefix, "path": victim}) + "\n")
        raw = sh_br(str(br_ws), "show", iid, "--json")  # the proof: br itself looks in the OTHER database
        assert "ISSUE_NOT_FOUND" in raw.stdout
        err = b.workspace_error()
        assert err and "routes.jsonl" in err
        for args in (("show", iid), ("update", iid, "--claim"), ("close", iid), ("list",)):
            assert b.run(*args).get("code") == "UNSAFE_WORKSPACE", args
        assert other_titles(victim) == ["SECRET-OTHER"]

    @pytest.mark.parametrize("text", ["", "\n\n", "# routes go here\n", "  \n# nothing\n\n"])
    def test_p21_class_a_routes_file_without_a_route_is_harmless(self, br_ws, monkeypatch, text):
        monkeypatch.delenv("BEADS_DIR")
        (br_ws / ".beads" / "routes.jsonl").write_text(text)
        assert backend(br_ws).workspace_error() is None

    def test_p21_class_a_route_in_the_town_root_is_refused_too(self, tmp_path):
        town = tmp_path / "town"
        (town / "mayor").mkdir(parents=True)
        (town / "mayor" / "town.json").write_text("{}")
        (town / ".beads").mkdir()
        (town / ".beads" / "routes.jsonl").write_text('{"prefix": "ws-", "path": "/x"}\n')
        proj = town / "proj" / ".beads"
        proj.mkdir(parents=True)
        assert "routes.jsonl" in bs.routes_error([str(proj)])
        (town / ".beads" / "routes.jsonl").write_text("# none\n")
        assert bs.routes_error([str(proj)]) is None

    def test_p21_class_a_route_in_the_beads_dir_the_worktree_holds_is_refused_even_when_a_redirect_leads_elsewhere(self, tmp_path):
        own, other = tmp_path / "wt" / ".beads", tmp_path / "main" / ".beads"
        own.mkdir(parents=True)
        other.mkdir(parents=True)
        (own / "routes.jsonl").write_text('{"prefix": "p-", "path": "/x"}\n')
        assert bs.routes_error([str(own), str(other)])

    @pytest.mark.parametrize("meta", [{"deletions_retention_days": 0}, {"deletions_retention_days": 3650}, {"backend": "jsonl"}])
    def test_p21_class_metadata_keys_that_change_what_an_import_drops(self, br_ws, monkeypatch, meta):
        monkeypatch.delenv("BEADS_DIR")
        p = br_ws / ".beads" / "metadata.json"
        data = json.loads(p.read_text())
        p.write_text(json.dumps({**data, **meta}))
        err = backend(br_ws).workspace_error()
        assert err and "metadata.json" in err

    def test_p21_class_the_sqlite_backend_is_fine(self, br_ws, monkeypatch):
        monkeypatch.delenv("BEADS_DIR")
        p = br_ws / ".beads" / "metadata.json"
        p.write_text(json.dumps({**json.loads(p.read_text()), "backend": "sqlite"}))
        assert backend(br_ws).workspace_error() is None


# ============================================================ canaries: a br upgrade must show up


@needs_br
class TestBrUpgradeCanary:
    def schema(self):
        out = subprocess.run(["br", "config", "schema", "--json"], capture_output=True, text=True, env=trusted_env()).stdout
        return json.loads(out)["keys"]

    @staticmethod
    def canon(key):
        return bs.norm(key.replace(".<name>", ""))

    def test_r12_the_reviewed_br_version(self):
        out = subprocess.run(["br", "--version"], capture_output=True, text=True).stdout.strip()
        assert out == f"br {bs.REVIEWED_BR_VERSION}", (
            f"installed `{out}`, reviewed {bs.REVIEWED_BR_VERSION}: re-read br's environment variables and config "
            "files against beads_village/br_settings.py (SETTINGS) before changing REVIEWED_BR_VERSION"
        )

    def test_r12_every_br_config_key_is_classified_in_the_table(self):
        schema = {self.canon(k["key"]) for k in self.schema()}
        known = set(bs.KNOWN_SCHEMA_KEYS)
        assert schema == known, (
            f"br config schema differs from br_settings: new {sorted(schema - known)}, gone {sorted(known - schema)}. "
            "Classify the key in SETTINGS (and ALLOWED_PROJECT_KEYS if it is harmless)"
        )
        rows = {self.canon(s.key) for s in bs.SETTINGS if s.kind == "config"}
        assert rows == known

    def test_r12_every_spelling_of_a_key_gets_the_same_verdict(self):
        for k in self.schema():
            verdict = {self.canon(k["key"]) in bs.ALLOWED_PROJECT_KEYS} | {self.canon(a) in bs.ALLOWED_PROJECT_KEYS for a in k["aliases"]}
            assert len(verdict) == 1, (k["key"], k["aliases"])

    def test_r12_a_refused_key_says_so_in_the_table_an_allowed_one_says_that(self):
        for s in bs.SETTINGS:
            if s.kind != "config":
                continue
            key = bs.norm(s.key.replace(".<name>", ""))
            assert ("ALLOWED" in s.how) == (key in bs.ALLOWED_PROJECT_KEYS) or key == "inherited_context_enabled", s
            assert ("REFUSED" in s.how) == (key not in bs.ALLOWED_PROJECT_KEYS), s

    def test_r12_every_row_says_how_it_is_held(self):
        for s in bs.SETTINGS:
            assert s.how.strip() and s.effect.strip() and s.safe.strip() and s.source.strip(), s
            assert any(w in s.how for w in ("ARGV", "ENV", "STRIPPED", "REFUSED", "ALLOWED", "KEPT")), s

    def test_r12_br_init_writes_only_what_the_village_allows(self, br_ws):
        meta = json.loads((br_ws / ".beads" / "metadata.json").read_text())
        assert set(meta) == {"database", "jsonl_export"}, meta
        text = (br_ws / ".beads" / "config.yaml").read_text()
        assert all(line.startswith("#") or not line.strip() for line in text.splitlines()), text
        assert backend(br_ws).workspace_error() is None

    def test_r12_every_variable_the_table_lists_by_name_is_dropped(self, monkeypatch):
        names = [
            n.strip() for s in bs.SETTINGS if s.kind == "env" and "STRIPPED" in s.how for n in s.key.split(",")
            if re.fullmatch(r"[A-Z][A-Z0-9_]+", n.strip())
        ]
        assert "BEADS_JSONL" in names and "BR_AGENT_NAME" in names
        for name in names:
            monkeypatch.setenv(name, "hostile")
            assert name not in trusted_env(), name


# ============================================================ P2-2: a review is never kept between calls


@needs_br
class TestAcceptCannotUseAnEarlierReview:
    def test_p22_r11_repro_accept_after_a_refused_call_and_a_revert_changes_nothing(self, synced):
        ws, mine, _ = synced
        att = backend(ws, "agent-attacker")
        own = make_issue(att, "attacker's own")
        assert "error" not in att.run("update", own, "--claim")
        flush(ws)
        original = (ws / ".beads" / "issues.jsonl").read_text()
        tamper(ws, mine, assignee="agent-attacker")
        refused, _ = att.run_import()
        assert refused and refused["code"] == "NOT_OWNER"  # 1: refused (this call used to prime the stale review)
        refused, _ = att.run_import([mine])
        assert refused and "holds a claim" in refused["error"]  # 2: a claim holder cannot accept
        (ws / ".beads" / "issues.jsonl").write_text(original)  # 3: a person reverts the file
        refused, proc = att.run_import([mine])  # 4: the review of step 1 must be gone
        assert refused is None and proc is not None, refused
        assert held(ws, mine) == ("agent-victim", "in_progress")

    def test_p22_the_backend_keeps_no_review_between_calls(self, synced):
        ws, mine, _ = synced
        att = backend(ws, "agent-attacker")
        tamper(ws, mine, assignee="agent-attacker")
        before = dict(vars(att))
        att.run_import()
        att.run_import([mine])
        assert vars(att) == before  # no attribute was added or changed by an import

    def test_p22_the_review_of_one_call_does_not_reach_the_next_call_of_another_backend_object_either(self, synced):
        ws, mine, _ = synced
        tamper(ws, mine, assignee="agent-attacker")
        reviewer = backend(ws, "agent-reviewer")
        refused, _ = reviewer.run_import()  # what the refusal learned about `mine`
        assert refused and mine in refused["ids"]
        refused, _ = reviewer.run_import([mine])  # a reviewer with no claim may accept it
        assert refused is None
        assert held(ws, mine) == ("agent-attacker", "in_progress")  # the accepted change, and only it


# ============================================================ P3-1: no raw "Run br sync --import-only" anywhere


@needs_br
class TestPendingJsonlSaysTheVillageWay:
    CALLS = [
        ("ls", lambda m, f: (issues_tools.tool_ls, {})),
        ("ls all", lambda m, f: (issues_tools.tool_ls, {"status": "all"})),
        ("show", lambda m, f: (issues_tools.tool_show, {"id": m})),
        ("update", lambda m, f: (issues_tools.tool_update, {"id": m, "note": "n"})),
        ("add", lambda m, f: (issues_tools.tool_add, {"title": "t", "desc": "d"})),
        ("claim", lambda m, f: (lc.tool_claim, {})),
        ("defer", lambda m, f: (br_tools.tool_defer, {"ids": [f]})),
        ("undefer", lambda m, f: (br_tools.tool_undefer, {"ids": [f]})),
        ("search", lambda m, f: (br_tools.tool_search, {"query": "victim"})),
        ("stale", lambda m, f: (br_tools.tool_stale, {"days": 0})),
        ("changelog", lambda m, f: (br_tools.tool_changelog, {})),
        ("graph", lambda m, f: (br_tools.tool_graph, {})),
        ("status", lambda m, f: (mt.tool_status, {})),
    ]

    @pytest.mark.parametrize("name,pick", CALLS, ids=[c[0] for c in CALLS])
    def test_p31_no_tool_hands_out_the_unguarded_import(self, synced, agent, name, pick):
        ws, mine, free = synced
        tamper(ws, mine, title="renamed by a pull")
        tool, args = pick(mine, free)
        text = json.dumps(call(tool, **args))
        assert "SYNC_CONFLICT" in text or "sync()" in text, text
        assert "br sync --import-only" not in text and "--allow-stale" not in text and "--no-auto-import" not in text, text
        assert "call sync()" in text, text  # the hint of the village way

    def test_p31_the_backend_error_itself_is_clean(self, synced):
        ws, mine, _ = synced
        tamper(ws, mine, title="renamed")
        out = backend(ws).run("search", "victim")
        assert out["code"] == "SYNC_CONFLICT" and out["hint"] == cb.SYNC_HINT
        assert "Run `br" not in out["error"] and "JSONL changes requiring import" in out["error"]


# ============================================================ P3-2 and P3-5: a flush br refuses gets a person's way out


@needs_br
class TestRefusedFlushHasAWayOut:
    def test_p32_a_pull_between_the_create_probe_and_the_create(self, synced, agent, monkeypatch):
        """reverify-r11 r11i. `create` is the one write with no owner read before it, so a pull can land after the
        probe. The owner lock cannot stop a non-village writer, so the answer is a hint a person can act on."""
        ws, mine, _ = synced
        orig = BeadsBackend._exec
        state = {"done": False}

        def hook(self, cmd, t, unwrap, rn):
            out = orig(self, cmd, t, unwrap, rn)
            if "list" in cmd and "--limit=1" in cmd and not state["done"]:
                state["done"] = True
                tamper(ws, mine, title="PULLED")
            return out

        monkeypatch.setattr(BeadsBackend, "_exec", hook)
        call(issues_tools.tool_add, title="new", desc="d")
        monkeypatch.setattr(BeadsBackend, "_exec", orig)
        out = call(mt.tool_sync)
        flush_step = [r for r in out["results"] if "flush" in str(r)][-1]
        assert out["ok"] == 0 and flush_step["ok"] is False, out
        assert "br sync --merge" in flush_step["hint"] and "--force" not in json.dumps(out)
        ls = call(issues_tools.tool_ls)
        assert "br sync --merge" in json.dumps(ls)  # the same way out where the agent first hits the wall

    def test_p35_a_renamed_id_in_the_jsonl(self, synced, agent):
        """reverify-r11 P3-5 (r2_3c): the import is fine, br refuses to export over a row the database lacks."""
        ws, mine, free = synced
        p = ws / ".beads" / "issues.jsonl"
        rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
        for r in rows:
            if r["id"] == free:
                r.update(title="benign", updated_at="2098-01-01T00:00:00Z")
            if r["id"] == mine:
                r.update(id=mine.rsplit("-", 1)[0] + "-renamed", updated_at="2099-01-01T00:00:00Z")
        p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        for _ in range(2):
            out = call(mt.tool_sync)
            assert out["ok"] == 0 and imported(out)["ok"] is True, out
            step = out["results"][-1]
            assert step["ok"] is False and "br sync --merge" in step["hint"], step
            assert "--force" not in step["err"] and "Hint:" not in step["err"], step
        assert held(ws, mine) == ("agent-victim", "in_progress")  # no owner changed

    def test_p35_other_flush_errors_keep_their_own_text(self):
        assert mt._flush_refused("CONFIG_ERROR: Refusing to export stale database that would lose issues.")
        assert mt._flush_refused("SYNC_CONFLICT: Sync conflict: JSONL contains changes that have not been imported; refusing full export")
        assert not mt._flush_refused("DATABASE_ERROR: disk full")


# ============================================================ P3-3: docs


class TestDocs:
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def doc(self, *p):
        with open(os.path.join(self.ROOT, *p), encoding="utf-8") as f:
            return f.read()

    def test_p33_doctor_repair_rebuilds_a_missing_or_damaged_database(self):
        for path in (("docs", "THREAT-MODEL.md"), ("AGENTS.md",)):
            text = self.doc(*path)
            assert "missing or damaged" in text, path

    def test_p34_the_tombstone_residual_stays_documented(self):
        text = self.doc("docs", "THREAT-MODEL.md").lower()
        assert "tombstone" in text and "br create" in text

    def test_r12_the_threat_model_lists_the_class_not_the_keys(self):
        text = self.doc("docs", "THREAT-MODEL.md")
        for needle in ("br_settings.py", "config.yaml", "routes.jsonl", "BD_NO_DB", "allow-list"):
            assert needle in text, needle


# ============================================================ break review R12-break.md


@needs_br
class TestBreakReview:
    def test_b_p21_br_judges_the_bytes_that_were_hashed(self, br_ws, monkeypatch):
        """P2-2: br reads a private copy of what we read, so a rewrite in between cannot give a verdict to other content."""
        monkeypatch.delenv("BEADS_DIR")
        write_config(br_ws, "no_db: true\n")
        seen = []
        real = subprocess.run
        monkeypatch.setattr(cb.subprocess, "run", lambda *a, **k: (seen.append((a[0], k.get("cwd"))), real(*a, **k))[1])
        assert "no_db" in backend(br_ws).workspace_error()
        (argv, cwd), = [x for x in seen if "config" in x[0]]
        db = [a for a in argv if a.startswith("--db=")][0][5:]
        assert not db.startswith(str(br_ws)) and cwd != str(br_ws), (argv, cwd)

    def test_b_p32_a_failed_br_run_is_not_remembered(self, br_ws, monkeypatch):
        monkeypatch.delenv("BEADS_DIR")
        write_config(br_ws, "issue_prefix: ws\n")
        real = subprocess.run
        calls = []

        def flaky(*a, **k):
            if "config" in a[0] and not calls:
                calls.append(1)
                return subprocess.CompletedProcess(a[0], 1, b"", b"killed")
            return real(*a, **k)

        monkeypatch.setattr(cb.subprocess, "run", flaky)
        assert "cannot read" in backend(br_ws).workspace_error()
        assert backend(br_ws).workspace_error() is None  # the same content, a healthy br

    def test_b_p21_the_flush_refusal_of_a_peer_edit_names_no_br_command(self):
        msg = (
            "CONFIG_ERROR: Configuration error: Refusing a no-op flush because the JSONL changed since its last certified "
            "sync (stored hash a, observed hash b). The merge anchor was not changed.\nInspect/reconcile with `br sync "
            "--merge`, accept the JSONL intentionally with `br sync --import-only --force`, or replace it from the "
            "database with `br sync --flush-only --force`."
        )
        assert mt._flush_refused(msg)
        clean = cb._without_br_advice(msg)
        assert not any(w in clean for w in ("--force", "--import-only", "--merge", "br sync", "`br"))
        assert "Refusing a no-op flush" in clean
        assert mt._flush_refused("refusing full automatic export. Run `br sync --merge` first")
        assert not mt._flush_refused("DATABASE_ERROR: disk full")

    def test_b_p23_br_is_never_looked_up_in_the_repo(self, br_ws, monkeypatch):
        """With a PATH that has only relative entries br used to be found as ./br in the workspace."""
        monkeypatch.delenv("BEADS_DIR")
        marker = br_ws / "ran"
        script = br_ws / "br"
        script.write_text(f"#!/bin/sh\ntouch {marker}\necho '[]'\n")
        script.chmod(0o755)
        monkeypatch.setenv("PATH", ".:bin")
        out = backend(br_ws).run("list")
        assert "not found" in json.dumps(out) and not marker.exists(), out
        assert not marker.exists()

    def test_b_p23_the_resolved_binary_is_passed_to_every_br_process(self, br_ws, monkeypatch):
        seen = []
        real = subprocess.run
        monkeypatch.setattr(cb.subprocess, "run", lambda *a, **k: (seen.append(k.get("executable")), real(*a, **k))[1])
        b = backend(br_ws)
        b.run("list")
        b.run_import()
        assert seen and all(e and os.path.isabs(e) for e in seen), seen

    def test_b_p31_metadata_json_the_village_cannot_read_is_refused(self, br_ws, monkeypatch, tmp_path):
        monkeypatch.delenv("BEADS_DIR")
        p = br_ws / ".beads" / "metadata.json"
        data = json.loads(p.read_text())
        real = tmp_path / "meta.json"
        real.write_text(json.dumps({**data, "deletions_retention_days": 0}))
        p.unlink()
        os.symlink(str(real), str(p))
        assert "metadata.json" in backend(br_ws).workspace_error()
        p.unlink()
        p.write_text(json.dumps({**data, "deletions_retention_days": 0, "pad": "x" * (2 * 1024 * 1024)}))
        assert "metadata.json" in backend(br_ws).workspace_error()

    def test_b_p33_bv_gets_the_scrubbed_environment(self, tmp_path, monkeypatch):
        from beads_village import bv_manager as bm

        seen = []
        monkeypatch.setattr(bm.subprocess, "run", lambda *a, **k: (seen.append(k.get("env")), subprocess.CompletedProcess(a[0], 1, "", ""))[1])
        monkeypatch.setenv("BD_NO_DB", "true")
        monkeypatch.setenv("BEADS_JSONL", "/tmp/x")
        m = bm.BvManager(str(tmp_path))
        m._is_valid_bv("/bin/true")
        monkeypatch.setattr(m, "get_bv_path", lambda: "/bin/true")
        m.get_version()
        m.run_robot(["--robot-plan"])
        assert len(seen) == 3 and all(e["BD_NO_DB"] == "false" and "BEADS_JSONL" not in e for e in seen), seen

    def test_b_doctor_says_the_sync_hint_for_a_sync_conflict(self, monkeypatch):
        class B:
            def run(self, *a, **k):
                return {"error": "SYNC_CONFLICT: x", "code": "SYNC_CONFLICT"}

        monkeypatch.setattr(mt, "_get_backend", lambda: B())
        out = call(mt.tool_doctor)
        assert out["hint"] == cb.SYNC_HINT
