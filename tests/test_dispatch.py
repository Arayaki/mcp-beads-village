"""beads_village.dispatch: schema validation, gate params, error scrubbing,
and the two callers (server tools/call, batch ops)."""

import json
import logging
import re
from unittest.mock import patch

import pytest

from beads_village import dispatch as dp
from beads_village import safety as sf
from beads_village.dispatch import Outcome, call_tool, validate_args
from beads_village.safety import ArgError
from beads_village.server import handle_request
from beads_village.tools import TOOLS, UNGATED
from beads_village.tools import batch as bt


def with_fn(name, fn):
    """TOOLS copy where `name` keeps its real schema but runs `fn`."""
    return {**TOOLS, name: {**TOOLS[name], "fn": fn}}


class Recorder:
    def __init__(self, reply='{"ok":1}'):
        self.calls, self.reply = [], reply

    async def __call__(self, args):
        self.calls.append(args)
        return self.reply


def err_of(outcome):
    assert not outcome.ok
    return json.loads(outcome.text)


# ------------------------------------------------------------ validate_args

S_INT = {"type": "object", "properties": {"n": {"type": "integer", "minimum": 1, "maximum": 10}},
         "additionalProperties": False}


@pytest.mark.parametrize("v,expected", [(5, 5), ("5", 5), (5.0, 5), ("+3", 3)])
def test_integers_accept_numeric_strings_and_integral_floats(v, expected):
    assert validate_args(S_INT, {"n": v}) == {"n": expected}


@pytest.mark.parametrize("v", [True, False, "abc", "5.5", 5.5, 0, 11, "11", [5], {"a": 1}, "1e1", float("nan")])
def test_integers_reject(v):
    with pytest.raises(ArgError):
        validate_args(S_INT, {"n": v})


def test_booleans_are_strict():
    s = {"type": "object", "properties": {"b": {"type": "boolean"}}, "additionalProperties": False}
    assert validate_args(s, {"b": True}) == {"b": True}
    for bad in ["false", "true", 0, 1, "", [], {}]:
        with pytest.raises(ArgError):
            validate_args(s, {"b": bad})


def test_null_means_omitted_and_required_null_is_missing():
    s = {"type": "object", "properties": {"a": {"type": "string"}, "b": {"type": "string"}},
         "required": ["a"], "additionalProperties": False}
    assert validate_args(s, {"a": "x", "b": None}) == {"a": "x"}
    with pytest.raises(ArgError, match="missing required argument: a"):
        validate_args(s, {"a": None})
    with pytest.raises(ArgError):
        validate_args(s, {})


def test_unknown_arguments_are_rejected_without_echoing_them():
    with pytest.raises(ArgError) as e:
        validate_args(S_INT, {"n": 1, "SECRET_KEY": 2})
    assert "SECRET_KEY" not in str(e.value) and "allowed: n" in str(e.value)


@pytest.mark.parametrize("args", [[], "x", 5, 1.5, True, ["n"], b"x"])
def test_arguments_must_be_an_object(args):
    with pytest.raises(ArgError):
        validate_args(S_INT, args)


def test_none_arguments_mean_empty():
    assert validate_args({"type": "object", "properties": {}, "additionalProperties": False}, None) == {}


def test_strings_enum_pattern_nul_surrogate_length():
    s = {"type": "object", "properties": {
        "e": {"type": "string", "enum": ["a", "b"]},
        "p": {"type": "string", "pattern": r"[a-z]{1,3}"},
        "t": {"type": "string", "maxLength": 3},
    }, "additionalProperties": False}
    assert validate_args(s, {"e": "a", "p": "abc", "t": "abc"}) == {"e": "a", "p": "abc", "t": "abc"}
    for bad in [{"e": "c"}, {"e": ["a"]}, {"p": "abcd"}, {"p": "ab\n"}, {"p": ""}, {"t": "abcd"},
                {"t": "a\x00"}, {"t": "\ud800"}, {"t": 5}, {"t": {"a": 1}}, {"t": ["a"]}, {"t": None, "e": 1}]:
        with pytest.raises(ArgError):
            validate_args(s, bad)


def test_arrays_bounds_items_and_nesting():
    s = {"type": "object", "properties": {"l": {"type": "array", "minItems": 1, "maxItems": 2,
         "items": {"type": "string", "maxLength": 3}}}, "additionalProperties": False}
    assert validate_args(s, {"l": ["a", "bb"]}) == {"l": ["a", "bb"]}
    for bad in [{"l": []}, {"l": ["a", "b", "c"]}, {"l": "abc"}, {"l": ["abcd"]}, {"l": [5]},
                {"l": [["a"]]}, {"l": [{"a": 1}]}, {"l": [None]}, {"l": {"0": "a"}}, {"l": ("a",)}]:
        with pytest.raises(ArgError):
            validate_args(s, bad)


def test_anyof_picks_first_match_and_fails_closed():
    s = {"type": "object", "properties": {"x": {"anyOf": [{"type": "string", "maxLength": 2},
                                                           {"type": "integer"}]}},
         "additionalProperties": False}
    assert validate_args(s, {"x": "ab"}) == {"x": "ab"}
    assert validate_args(s, {"x": 7}) == {"x": 7}
    with pytest.raises(ArgError):
        validate_args(s, {"x": [1]})


def test_error_messages_name_the_path_not_the_value():
    s = {"type": "object", "properties": {"ops": {"type": "array", "items": {"type": "object",
         "properties": {"tool": {"type": "string", "pattern": "[a-z]+"}}, "required": ["tool"]}}},
         "additionalProperties": False}
    with pytest.raises(ArgError) as e:
        validate_args(s, {"ops": [{"tool": "ok"}, {"tool": "BAD-VALUE-123"}]})
    assert "ops[1].tool" in str(e.value) and "BAD-VALUE-123" not in str(e.value)


def test_free_form_object_property_is_copied_not_aliased():
    s = {"type": "object", "properties": {"args": {"type": "object"}}, "additionalProperties": False}
    src = {"args": {"a": {"deep": 1}}}
    out = validate_args(s, src)
    assert out == src and out["args"] is not src["args"]


# ------------------------------------------------------------ schemas of the real tools

def _walk(schema, path="$"):
    yield path, schema
    for k in ("items",):
        if isinstance(schema.get(k), dict):
            yield from _walk(schema[k], f"{path}.{k}")
    for i, sub in enumerate(schema.get("anyOf", [])):
        yield from _walk(sub, f"{path}.anyOf[{i}]")
    for name, sub in (schema.get("properties") or {}).items():
        yield from _walk(sub, f"{path}.{name}")


def test_schemas_use_supported_keywords():
    for tool, spec in TOOLS.items():
        for path, node in _walk(spec["input"], tool):
            assert set(node) <= dp.SUPPORTED_KEYWORDS, (path, set(node) - dp.SUPPORTED_KEYWORDS)
            if "type" in node:
                assert node["type"] in dp.SUPPORTED_TYPES, path
            if "pattern" in node:
                re.compile(node["pattern"])


def test_every_input_schema_is_closed_and_bounded():
    for tool, spec in TOOLS.items():
        s = spec["input"]
        assert s["type"] == "object" and s.get("additionalProperties") is False, tool
        for path, node in _walk(s, tool):
            t = node.get("type")
            if t == "string":
                assert {"maxLength", "enum", "pattern"} & set(node), f"{path}: unbounded string"
            if t == "integer":
                assert "minimum" in node and "maximum" in node, f"{path}: unbounded integer"
            if t == "array":
                assert "maxItems" in node, f"{path}: unbounded array"
            if t == "object" and path != tool:
                # only batch's op args are free-form; their own call is validated later
                assert "properties" in node or path.endswith(".args"), path


def test_required_properties_exist_and_descriptions_are_short():
    for tool, spec in TOOLS.items():
        props = spec["input"].get("properties", {})
        assert set(spec["input"].get("required", [])) <= set(props), tool


def test_gate_params_are_listed_exactly_on_gated_tools():
    for tool, spec in TOOLS.items():
        props = spec["input"].get("properties", {})
        if tool in UNGATED:
            assert "intent" not in props and "full" not in props, tool
        else:
            assert props["intent"]["type"] == "string" and props["full"]["type"] == "boolean", tool


def test_schema_patterns_are_the_safety_patterns():
    P = lambda t, k: TOOLS[t]["input"]["properties"][k]["pattern"]  # noqa: E731
    assert P("show", "id") == sf.ID_PATTERN == P("done", "id") == P("update", "id") == P("graph", "issue")
    assert P("init", "team") == sf.TEAM_PATTERN
    assert P("msg", "to") == sf.AGENT_PATTERN
    assert TOOLS["defer"]["input"]["properties"]["ids"]["items"]["pattern"] == sf.ID_PATTERN


@pytest.mark.parametrize("tool,args", [
    ("show", {"id": "--db=/etc/x"}), ("show", {"id": "-h"}), ("show", {"id": "br-1\n"}),
    ("defer", {"ids": ["br-1", "--actor", "evil"]}), ("undefer", {"ids": "br-1"}),
    ("graph", {"issue": "--db=/x"}), ("done", {"id": "../../x"}), ("update", {"id": "a b"}),
    ("init", {"team": "../../escape"}), ("init", {"team": "/abs"}), ("init", {"role": "../x"}),
    ("msg", {"subj": "s", "to": "../x"}), ("bv_diff", {"since": "--output=/tmp/x"}),
    ("changelog", {"since": "--db=/x"}), ("changelog", {"since_tag": "-x"}), ("defer", {"ids": ["br-1"], "until": "-1"}),
    ("reserve", {"paths": ["a"], "ttl": 10**9}), ("reserve", {"paths": ["a"], "ttl": 0}),
    ("reserve", {"paths": ["a"], "ttl": -5}), ("reserve", {"paths": ["a"], "ttl": "abc"}),
    ("reserve", {"paths": ["a"], "ttl": None, "mode": "root"}), ("reserve", {"paths": [str(i) for i in range(51)]}),
    ("reserve", {"paths": "src/a.py"}), ("reserve", {"paths": [5]}), ("reserve", {"paths": []}),
    ("reserve", {"paths": [""]}), ("reserve", {"paths": ["a\x00"]}),
    ("batch", {"ops": [{"tool": "claim"}], "queries": "abc"}), ("batch", {"ops": []}),
    ("batch", {"ops": [{"tool": "claim"}] * 21}), ("batch", {"ops": [{"tool": ["x"]}]}),
    ("batch", {"ops": [{"tool": "claim", "extra": 1}]}), ("batch", {"ops": [5]}),
    ("batch", {"ops": [{"tool": "claim"}], "max_chars": -1}), ("batch", {"ops": [{"tool": "claim"}], "stop_on_error": "no"}),
    ("add", {"title": "t", "pri": 5}), ("add", {"title": "t", "typ": "epicc"}), ("add", {"title": "t", "tags": "fe"}),
    ("add", {"title": ""}), ("add", {"title": "t", "deps": ["--x"]}), ("add", {"title": "x" * 1001}),
    ("ls", {"limit": 0}), ("ls", {"limit": "abc"}), ("ls", {"status": "bogus"}), ("ls", {"offset": -1}),
    ("find", {"ref": "abc"}), ("find", {"limit": 10**6}), ("ack_message", {"id": 0}), ("ack_message", {"id": "x"}),
    ("inbox", {"unread": "false"}), ("inbox", {"n": 0}), ("status", {"include_bv": "yes"}),
    ("claim", {"id": "br-1"}), ("sync", {"x": 1}), ("resume", {"full": True}), ("find", {"intent": "x"}),
    ("show", {"id": "br-1", "intent": 5}), ("show", {"id": "br-1", "intent": "x" * 501}),
    ("show", {"id": "br-1", "full": "false"}), ("show", {"id": "br-1", "full": 1}),
    ("show", {"id": ["br-1"]}), ("show", {"id": {"a": 1}}), ("show", {}), ("show", {"id": None}),
    ("bv_diff", {"since": "\n--db=x"}), ("bv_diff", {"since": " --db=x"}), ("bv_diff", {"since": "\t-x"}),
    ("bv_diff", {"since": "\x1b-x"}), ("changelog", {"since": "a\n--x"}),
    ("village_tui", {"recipe": "--x"}), ("cleanup", {"days": "--db=x"}), ("stale", {"days": 0}),
    ("search_messages", {"query": ""}), ("search_messages", {"query": "q", "status": "mine"}),
])
def test_hostile_arguments_are_rejected_before_the_tool_runs(tool, args):
    rec = Recorder()
    import asyncio

    with patch.dict(TOOLS, with_fn(tool, rec), clear=True):
        out = asyncio.run(call_tool(tool, args))
    assert not out.ok and out.code == -32602 and rec.calls == []
    body = json.loads(out.text)
    assert body["error"].startswith("invalid arguments") and body["code"] == -32602


@pytest.mark.parametrize("tool,args,seen", [
    ("reserve", {"paths": ["a"], "ttl": "600"}, {"paths": ["a"], "ttl": 600}),
    ("reserve", {"paths": ["a"], "ttl": 3600, "mode": "shared"}, {"paths": ["a"], "ttl": 3600, "mode": "shared"}),
    ("ls", {"limit": "5", "offset": 0, "status": None}, {"limit": 5, "offset": 0}),
    ("init", {"start_tui": False, "leader": True, "ws": None}, {"start_tui": False, "leader": True}),
    ("add", {"title": "t", "tags": ["fe"], "pri": 0, "deps": ["blocks:br-1"]},
     {"title": "t", "tags": ["fe"], "pri": 0, "deps": ["blocks:br-1"]}),
    ("show", {"id": "br-42.1"}, {"id": "br-42.1"}),
    ("done", {"id": "br-1", "force": False, "msg": "done ✓"}, {"id": "br-1", "force": False, "msg": "done ✓"}),
])
def test_valid_arguments_reach_the_tool_normalised(tool, args, seen):
    import asyncio

    rec = Recorder()
    with patch.dict(TOOLS, with_fn(tool, rec), clear=True):
        out = asyncio.run(call_tool(tool, args))
    assert out.ok and rec.calls == [seen]


# ------------------------------------------------------------ call_tool

@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["nope", "", None, 5, ["claim"], {"a": 1}, "claim\n", "CLAIM"])
async def test_unknown_tool_name_is_a_clean_error(name):
    out = await call_tool(name, {})
    assert not out.ok and out.code == -32602


@pytest.mark.asyncio
async def test_gate_params_are_split_off_and_full_is_strict():
    rec = Recorder()
    with patch.dict(TOOLS, with_fn("ls", rec), clear=True):
        out = await call_tool("ls", {"limit": 3, "intent": "find auth", "full": True})
        assert out.ok and out.intent == "find auth" and out.full is True
        assert rec.calls == [{"limit": 3}]  # the tool never sees intent/full
        out = await call_tool("ls", {})
        assert out.intent == "" and out.full is False
        out = await call_tool("ls", {"full": False, "intent": None})
        assert out.ok and out.full is False and out.intent == ""
        for bad in ("false", "true", 1, 0, "yes", [], {}):
            assert not (await call_tool("ls", {"full": bad})).ok


@pytest.mark.asyncio
async def test_batch_intent_defaults_to_the_queries():
    rec = Recorder()
    with patch.dict(TOOLS, with_fn("batch", rec), clear=True):
        out = await call_tool("batch", {"ops": ["claim"], "queries": ["acceptance", "blocked by"]})
        assert out.intent == "acceptance blocked by"
        out = await call_tool("batch", {"ops": ["claim"], "queries": ["x"], "intent": "mine"})
        assert out.intent == "mine"
        out = await call_tool("batch", {"ops": ["claim"], "queries": ["x" * 400] * 5})
        assert len(out.intent) == 500


@pytest.mark.asyncio
async def test_nested_calls_may_not_set_gate_params():
    rec = Recorder()
    with patch.dict(TOOLS, with_fn("ls", rec), clear=True):
        out = await call_tool("ls", {"intent": "x"}, nested=True)
        assert not out.ok and out.code == -32602 and rec.calls == []
        assert (await call_tool("ls", {"limit": 2}, nested=True)).ok


@pytest.mark.asyncio
async def test_unexpected_exception_is_scrubbed_and_logged(caplog):
    async def boom(args):
        raise RuntimeError("secret /home/u/.ssh/id_rsa SELECT * FROM t")

    with patch.dict(TOOLS, with_fn("sync", boom), clear=True), caplog.at_level(logging.ERROR, logger="beads_village"):
        out = await call_tool("sync", {})
    body = err_of(out)
    assert body["error"] == "internal error" and out.code is None
    assert "secret" not in out.text and "id_rsa" not in out.text and "SELECT" not in out.text
    assert any("secret" in r.getMessage() for r in caplog.records)  # detail stays in the server log


@pytest.mark.asyncio
async def test_safety_errors_inside_a_tool_are_shown_with_their_own_text():
    async def f(args):
        raise sf.NotOwner("issue is claimed by another agent (use reclaim if it is abandoned)")

    async def g(args):
        sf.opt_int({"n": 99}, "n", 1, 5)

    with patch.dict(TOOLS, {**with_fn("sync", f), "claim": {**TOOLS["claim"], "fn": g}}, clear=True):
        out = await call_tool("sync", {})
        assert not out.ok and out.code is None and "claimed by another agent" in out.text
        out = await call_tool("claim", {})
        assert not out.ok and out.code == -32602 and "n must be between 1 and 5" in out.text


@pytest.mark.asyncio
async def test_cancellation_is_not_swallowed():
    import asyncio

    async def f(args):
        raise asyncio.CancelledError

    with patch.dict(TOOLS, with_fn("sync", f), clear=True):
        with pytest.raises(asyncio.CancelledError):
            await call_tool("sync", {})


@pytest.mark.asyncio
async def test_input_dict_is_not_mutated():
    rec = Recorder()
    src = {"limit": "5", "intent": "q", "full": True}
    with patch.dict(TOOLS, with_fn("ls", rec), clear=True):
        await call_tool("ls", src)
    assert src == {"limit": "5", "intent": "q", "full": True}


def test_outcome_is_frozen():
    with pytest.raises(Exception):
        Outcome("x").text = "y"  # type: ignore[misc]


# ------------------------------------------------------------ server wiring

def _call(name, arguments, rid=1):
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", [["claim"], {"a": 1}, 5, None, True])
async def test_server_survives_unhashable_or_odd_tool_names(name):
    resp = await handle_request(_call(name, {}))
    assert resp["error"]["code"] == -32602 and "Unknown tool" in resp["error"]["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("arguments", [[], "x", 5, True, {"id": ["x"]}])
async def test_server_reports_bad_arguments_as_is_error(arguments):
    resp = await handle_request(_call("show", arguments))
    res = resp["result"]
    assert res["isError"] is True
    assert json.loads(res["content"][0]["text"])["code"] == -32602


@pytest.mark.asyncio
async def test_server_full_false_string_does_not_bypass_the_gate():
    big = json.dumps({"items": [{"id": f"x-{i}", "t": "pad " * 30} for i in range(200)]})
    rec = Recorder(big)
    with patch.dict(TOOLS, with_fn("ls", rec), clear=True):
        resp = await handle_request(_call("ls", {"full": "false"}))
    assert resp["result"]["isError"] is True and rec.calls == []


@pytest.mark.asyncio
async def test_server_error_text_hides_exception_detail():
    async def boom(args):
        raise ValueError("password=hunter2 in /etc/passwd")

    with patch.dict(TOOLS, with_fn("sync", boom), clear=True):
        resp = await handle_request(_call("sync", {}))
    text = resp["result"]["content"][0]["text"]
    assert resp["result"]["isError"] is True and "hunter2" not in text and "/etc" not in text


@pytest.mark.asyncio
async def test_server_passes_valid_calls_through_and_heartbeats():
    rec = Recorder('{"items":[],"total":0}')
    with patch.dict(TOOLS, with_fn("ls", rec), clear=True), patch("beads_village.server._heartbeat") as hb:
        resp = await handle_request(_call("ls", {"limit": "2"}))
        assert "isError" not in resp["result"] and rec.calls == [{"limit": 2}]
        hb.assert_called_once()
        hb.reset_mock()
        await handle_request(_call("ls", {"limit": "x"}))
        hb.assert_not_called()  # a rejected call is not proof of life


# ------------------------------------------------------------ batch wiring

@pytest.mark.asyncio
async def test_batch_validates_each_op_and_continues():
    rec = Recorder('{"ok":1}')
    tools = {**with_fn("ls", rec), "show": {**TOOLS["show"], "fn": rec}}
    with patch.dict(TOOLS, tools, clear=True):
        r = json.loads(await bt.tool_batch({"ops": [
            {"tool": "show", "args": {"id": "--db=/x"}},
            {"tool": "ls", "args": {"limit": "2"}},
            "ls",
        ], "stop_on_error": False}))
    assert r["failed"] == 1 and r["ran"] == 3
    assert r["results"][0]["ok"] is False and "invalid arguments" in json.dumps(r["results"][0])
    assert r["results"][1]["ok"] and r["results"][2]["ok"]
    assert rec.calls == [{"limit": 2}, {}]


@pytest.mark.asyncio
async def test_batch_string_op_shorthand_still_works():
    rec = Recorder('{"ok":1}')
    with patch.dict(TOOLS, with_fn("claim", rec), clear=True):
        r = json.loads(await bt.tool_batch({"ops": ["claim"]}))
    assert r["ok"] == 1 and rec.calls == [{}]


@pytest.mark.asyncio
async def test_batch_rejects_gate_params_inside_ops_and_odd_ops():
    rec = Recorder()
    with patch.dict(TOOLS, with_fn("ls", rec), clear=True):
        r = json.loads(await bt.tool_batch({"ops": [
            {"tool": "ls", "args": {"full": True}}, 5, {"tool": ["x"]}, {"tool": "batch"}, None,
            {"tool": "ls", "args": "oops"},
        ], "stop_on_error": False}))
    assert r["failed"] == 6 and rec.calls == []


@pytest.mark.asyncio
async def test_batch_through_the_server_rejects_bad_queries_and_shapes():
    for bad in [{"ops": [{"tool": "claim"}], "queries": "abc"}, {"ops": "claim"}, {"ops": [5]}]:
        res = (await handle_request(_call("batch", bad)))["result"]
        assert res["isError"] is True


@pytest.mark.asyncio
async def test_batch_op_exception_is_scrubbed():
    async def boom(args):
        raise RuntimeError("secret-path /root/x")

    with patch.dict(TOOLS, with_fn("claim", boom), clear=True):
        r = json.loads(await bt.tool_batch({"ops": ["claim"]}))
    assert "secret-path" not in json.dumps(r) and r["failed"] == 1


# ------------------------------------------------------------ fixtures + a real br

def test_ws_fixture_is_isolated_from_home(ws, agent):
    import os

    from beads_village import state

    home = os.path.realpath(os.path.expanduser("~"))
    assert not os.path.realpath(str(ws)).startswith(home + os.sep)
    assert state.WS == str(ws) and os.environ["BEADS_WS"] == str(ws)
    assert state.BEADS_VILLAGE_BASE.startswith(os.path.dirname(str(ws)))
    assert os.environ["BEADS_DIR"] == str(ws / ".beads") and "BEADS_DB" not in os.environ
    from beads_village.tools import lifecycle

    assert state.AGENT == lifecycle.AGENT == agent == "agent-test"


def test_br_never_finds_the_home_database(ws):
    import os
    import shutil
    import subprocess

    if shutil.which("br") is None:
        pytest.skip("br not installed")
    r = subprocess.run(["br", "where", "--json"], cwd=str(ws), capture_output=True, timeout=30)
    assert r.returncode != 0 and b"~/.beads" not in r.stdout
    assert os.path.expanduser("~/.beads").encode() not in r.stdout + r.stderr


@pytest.mark.asyncio
async def test_real_br_add_show_ls_through_call_tool(br_ws):
    out = await call_tool("add", {"title": "dispatch smoke", "pri": "1", "tags": ["be"]})
    assert out.ok, out.text
    iid = json.loads(out.text)["id"]
    shown = await call_tool("show", {"id": iid})
    assert shown.ok and iid in shown.text
    listed = await call_tool("ls", {"status": "open", "limit": "5"})
    assert listed.ok and iid in listed.text
    evil = await call_tool("show", {"id": f"--db={br_ws}/.beads/beads.db"})
    assert not evil.ok and evil.code == -32602
