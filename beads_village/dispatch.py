"""The one validated entry point for running a tool.

`server._call_tool` (a tools/call request) and `tools.batch` (each op) both go
through `call_tool`. It does, in this order:

1. check the arguments against the tool's own input schema (`validate_args`);
2. split off the output-gate controls `intent` and `full`;
3. run the tool;
4. turn every failure into a fixed, safe error message.

So a tool function only ever sees arguments that match its schema, and no
exception text, path or SQL reaches the agent.

Schema subset understood by `validate_args` (anything else is a bug and is
caught by tests/test_dispatch.py::test_schemas_use_supported_keywords):
  type: string | integer | boolean | array | object
  properties, required, dependentRequired, additionalProperties, items, anyOf
  enum, minimum, maximum, minLength, maxLength, minItems, maxItems
  pattern  (matched with fullmatch: implicitly anchored, so a trailing "\\n"
            cannot pass a `$`)
Behaviour that differs from plain JSON Schema, on purpose:
  - unknown properties are rejected whenever the object lists `properties`
    and does not say `additionalProperties: true`;
  - a property sent as null counts as omitted (required + null = missing);
  - an integer property also accepts a numeric string ("10") and an integral
    float (5.0); booleans never coerce ("false" is an error, not true);
  - strings may not contain NUL or lone surrogates.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, Optional

from .helpers import j
from .safety import ArgError, SafetyError, as_int, check_text, scrub
from .tools import TOOLS

log = logging.getLogger("beads_village")

ERR_INVALID_PARAMS = -32602
GATE_PARAMS = ("intent", "full")

# Keywords validate_args implements. Listed here so a test can reject a schema
# that silently relies on one it ignores.
SUPPORTED_KEYWORDS = frozenset({
    "type", "properties", "required", "additionalProperties", "items", "anyOf",
    "enum", "minimum", "maximum", "minLength", "maxLength", "minItems", "maxItems",
    "pattern", "description", "dependentRequired",
})
SUPPORTED_TYPES = frozenset({"string", "integer", "boolean", "array", "object"})


@dataclass(frozen=True)
class Outcome:
    """Result of `call_tool`.

    text    JSON text: the tool's reply, or `{"error", ...}` when `ok` is False.
    ok      False when the arguments were rejected or the tool raised. The
            server then skips the heartbeat and the output gate.
    intent  gate control for the server (empty when none)
    full    gate control for the server (True only for JSON `true`)
    code    JSON-RPC style code for a rejected call (-32602), else None
    """

    text: str
    ok: bool = True
    intent: str = ""
    full: bool = False
    code: Optional[int] = None


@lru_cache(maxsize=256)
def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern)


def _validate(v: Any, schema: dict, path: str) -> Any:
    """Return `v` checked against `schema` (coerced where documented).
    Messages name the schema path only, never the offending value."""
    if "anyOf" in schema:
        for sub in schema["anyOf"]:
            try:
                return _validate(v, sub, path)
            except ArgError:
                continue
        raise ArgError(f"{path} does not match any allowed form")

    t = schema.get("type")
    if t == "string":
        v = check_text(v, path, schema.get("maxLength", 1_000_000), schema.get("minLength", 0))
        if "enum" in schema and v not in schema["enum"]:
            raise ArgError(f"{path} must be one of: {', '.join(schema['enum'])}")
        if "pattern" in schema and not _rx(schema["pattern"]).fullmatch(v):
            raise ArgError(f"{path} has an invalid format")
        return v

    if t == "integer":
        n = as_int(v, path)
        lo, hi = schema.get("minimum"), schema.get("maximum")
        if (lo is not None and n < lo) or (hi is not None and n > hi):
            raise ArgError(f"{path} must be between {lo} and {hi}")
        return n

    if t == "boolean":
        if not isinstance(v, bool):
            raise ArgError(f"{path} must be true or false")
        return v

    if t == "array":
        if not isinstance(v, list):
            raise ArgError(f"{path} must be a list")
        lo, hi = schema.get("minItems", 0), schema.get("maxItems")
        if len(v) < lo or (hi is not None and len(v) > hi):
            raise ArgError(f"{path} must have {lo}-{hi if hi is not None else 'any number of'} items")
        item = schema.get("items")
        return [_validate(x, item, f"{path}[{i}]") for i, x in enumerate(v)] if item else list(v)

    if t == "object":
        if not isinstance(v, dict):
            raise ArgError(f"{path} must be an object")
        props = schema.get("properties")
        if props is None:
            return dict(v)  # free-form (batch op args): checked when that op runs
        if schema.get("additionalProperties") is not True:
            extra = [k for k in v if k not in props]
            if extra:
                raise ArgError(f"{path} has an unknown argument; allowed: {', '.join(sorted(props))}")
        out: Dict[str, Any] = {}
        for k, sub in props.items():
            if v.get(k) is None:
                continue  # missing or null: omitted
            out[k] = _validate(v[k], sub, k if path == "arguments" else f"{path}.{k}")
        missing = [k for k in schema.get("required", []) if k not in out]
        if missing:
            raise ArgError(f"missing required argument: {', '.join(missing)}")
        for k, needs in schema.get("dependentRequired", {}).items():
            lacking = [n for n in needs if n not in out] if k in out else []
            if lacking:
                raise ArgError(f"{k} needs: {', '.join(lacking)}")
        return out

    raise ArgError(f"{path} has an unsupported schema")  # a bug in a schema, not in the call


def validate_args(schema: dict, args: Any) -> dict:
    """Validate and normalise a tool's `arguments` against its input schema.
    `None` means no arguments. Raises ArgError. Returns a new dict."""
    if args is None:
        args = {}
    return _validate(args, schema, "arguments")


def _fail(text: str, code: Optional[int] = None, hint: str = "") -> Outcome:
    body: Dict[str, Any] = {"error": text}
    if code is not None:
        body["code"] = code
    if hint:
        body["hint"] = hint
    return Outcome(text=j(body), ok=False, code=code)


async def call_tool(name: Any, args: Any, *, nested: bool = False) -> Outcome:
    """Validate, run and contain one tool call. Never raises (except
    CancelledError / KeyboardInterrupt).

    `nested=True` is for batch ops: `intent` and `full` belong to the outer
    call, so an op that sets them is rejected.
    """
    tool = TOOLS.get(name) if isinstance(name, str) else None
    if tool is None:
        return _fail("unknown tool", ERR_INVALID_PARAMS)
    try:
        clean = validate_args(tool["input"], args)
        gate = {k: clean.pop(k) for k in GATE_PARAMS if k in clean}
        if nested and gate:
            raise ArgError("intent and full are not allowed inside batch; set them on the batch call")
        intent = gate.get("intent") or ""
        if name == "batch" and not intent and clean.get("queries"):
            intent = " ".join(clean["queries"])[:500]  # same cap as the intent schema
        text = await tool["fn"](clean)
        return Outcome(text=text, intent=intent, full=gate.get("full") is True)
    except ArgError as e:
        return _fail(f"invalid arguments: {e}", ERR_INVALID_PARAMS,
                     "Check the tool's inputSchema (tools/list).")
    except SafetyError as e:
        return _fail(scrub(e), None, f"Tool '{name}' refused the request.")
    except Exception as e:  # noqa: BLE001 - contain everything a tool can throw
        log.error("tool %s failed: %r", name, e, exc_info=True)  # detail stays server-side
        return _fail(scrub(e), None, f"Tool '{name}' failed. Try 'doctor' to check workspace health.")
