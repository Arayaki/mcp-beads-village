"""Run several tools in one call, then optionally ask questions of the results.

Two ideas from context-mode's ctx_batch_execute:
- gather AND query in one round trip: with `queries`, every op's result is
  indexed (FTS5) and only the chunks that answer the queries come back;
- never dump raw output: without queries each result is clipped head+tail.

Example: batch(ops=[{"tool": "show", "args": {"id": "x-1"}},
                    {"tool": "show", "args": {"id": "x-2"}}],
               queries=["acceptance criteria", "blocked by"])
Ops share session state, so claim() sets the task later ops use.
"""

import json

from .. import context_store as cs
from ..helpers import j

MAX_OPS = 20
# Tools that make no sense inside a batch.
_BLOCKED = {"batch", "village_tui"}


def smart_clip(text: str, max_chars: int) -> str:
    """Keep the head (60%) and tail (40%): starts and ends carry the signal."""
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    head = int(max_chars * 0.6)
    tail = max_chars - head
    return f"{text[:head]} …[{len(text) - max_chars} chars cut]… {text[-tail:]}"


def _clip(data, max_chars: int):
    text = j(data)
    if max_chars <= 0 or len(text) <= max_chars:
        return data
    return {"clipped": smart_clip(text, max_chars), "chars": len(text)}


async def _run_ops(ops, stop):
    from . import TOOLS
    from ..dispatch import call_tool  # lazy: dispatch imports this package

    results, failed = [], 0
    for op in ops:
        if isinstance(op, str):
            op = {"tool": op}
        name = op.get("tool", "") if isinstance(op, dict) else ""
        if not isinstance(name, str) or name in _BLOCKED or name not in TOOLS:
            res = {"error": "tool not allowed in batch"}
        else:
            # Same validated path as a direct call; failures come back as
            # {"error": ...} text, so the batch keeps going like before.
            out = await call_tool(name, op.get("args"), nested=True)
            try:
                res = json.loads(out.text)
            except (json.JSONDecodeError, TypeError):
                res = {"output": out.text}
        is_err = isinstance(res, dict) and bool(res.get("error")) and res.get("ok") != 1
        results.append({"tool": name, "ok": not is_err, "result": res})
        if is_err:
            failed += 1
            if stop:
                break
    return results, failed


async def tool_batch(args: dict) -> str:
    ops = args.get("ops") or []
    if not isinstance(ops, list) or not ops:
        return j({"error": "ops required", "hint": 'ops=[{"tool":"claim"}, ...]'})
    if len(ops) > MAX_OPS:
        return j({"error": f"too many ops ({len(ops)} > {MAX_OPS})"})

    stop = args.get("stop_on_error", True)
    max_chars = int(args.get("max_chars", 2000))
    queries = [q for q in (args.get("queries") or []) if str(q).strip()]

    results, failed = await _run_ops(ops, stop)
    out = {"ok": 0 if failed else 1, "ran": len(results), "of": len(ops), "failed": failed}
    if failed and stop and len(results) < len(ops):
        out["stopped_at"] = len(results) - 1

    if not queries:
        out["results"] = [
            {"tool": r["tool"], "ok": r["ok"], "result": _clip(r["result"], max_chars)}
            for r in results
        ]
        return j(out)

    # Gather + query: index every result, answer each query from the index.
    records = []
    for n, r in enumerate(results):
        res = r["result"]
        if isinstance(res, dict) and isinstance(res.get("items"), list):
            for item in res["items"]:
                records.append({"op": n, "tool": r["tool"], **(item if isinstance(item, dict) else {"v": item})})
        elif isinstance(res, list):
            for item in res:
                records.append({"op": n, "tool": r["tool"], **(item if isinstance(item, dict) else {"v": item})})
        else:
            records.append({"op": n, "tool": r["tool"], **(res if isinstance(res, dict) else {"v": res})})

    ref, chunks = cs.store("batch", j({"items": records}))
    out["ops"] = [
        {"tool": r["tool"], "ok": r["ok"], "bytes": len(j(r["result"]).encode())}
        for r in results
    ]
    answers = {}
    for q in queries:
        hits = cs.search(str(q), ref=ref, limit=3)
        answers[str(q)] = [
            {"seq": h["seq"], "title": h["title"], "body": smart_clip(h["body"], cs.SNIPPET_MAX)}
            for h in hits
        ]
    out["answers"] = answers
    out["stored"] = ref
    out["hint"] = f"All {len(chunks)} chunks indexed. find(query, ref={ref}) for more."
    return j(out)
