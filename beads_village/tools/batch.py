"""Run several tools in one call to save agent turns and tokens.

Example: batch(ops=[
    {"tool": "init", "args": {"role": "be"}},
    {"tool": "claim"},
    {"tool": "reserve", "args": {"paths": ["src/api/**"]}},
])
Tools share session state, so claim() sets the task that reserve() and
done() use afterwards.
"""

import json

from ..helpers import j

MAX_OPS = 20
# Tools that make no sense inside a batch.
_BLOCKED = {"batch", "village_tui"}


def _clip(data, max_chars: int):
    """Trim a result so one op can't flood the batch output."""
    text = j(data)
    if max_chars <= 0 or len(text) <= max_chars:
        return data
    return {"truncated": True, "chars": len(text), "head": text[:max_chars]}


async def tool_batch(args: dict) -> str:
    from . import TOOLS

    ops = args.get("ops") or []
    if not isinstance(ops, list) or not ops:
        return j({"error": "ops required", "hint": 'ops=[{"tool":"claim"}, ...]'})
    if len(ops) > MAX_OPS:
        return j({"error": f"too many ops ({len(ops)} > {MAX_OPS})"})

    stop = args.get("stop_on_error", True)
    max_chars = int(args.get("max_chars", 2000))

    results = []
    failed = 0
    for n, op in enumerate(ops):
        if isinstance(op, str):
            op = {"tool": op}
        name = (op or {}).get("tool", "")
        if name in _BLOCKED or name not in TOOLS:
            res = {"error": f"tool not allowed in batch: {name}"}
        else:
            try:
                raw = await TOOLS[name]["fn"](op.get("args") or {})
                try:
                    res = json.loads(raw)
                except (json.JSONDecodeError, TypeError):
                    res = {"output": raw}
            except Exception as e:  # keep going like a normal tool call would
                res = {"error": str(e)[:200]}

        is_err = isinstance(res, dict) and bool(res.get("error")) and res.get("ok") != 1
        results.append({"tool": name, "ok": not is_err, "result": _clip(res, max_chars)})
        if is_err:
            failed += 1
            if stop:
                break

    out = {
        "ok": 0 if failed else 1,
        "ran": len(results),
        "of": len(ops),
        "failed": failed,
        "results": results,
    }
    if failed and stop and len(results) < len(ops):
        out["stopped_at"] = len(results) - 1
    return j(out)
