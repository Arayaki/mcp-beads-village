---
name: beads-village
description: Use when working with beads-village MCP tools for multi-agent task coordination — covers init, claim, reserve, done lifecycle and common anti-patterns
---

# Beads Village Workflow

Multi-agent task coordination via MCP. Every session follows one lifecycle.

## Lifecycle (Mandatory Order)

```
init() → claim() → reserve(paths) → WORK → done(id, msg) → RESTART SESSION
```

```dot
digraph lifecycle {
  init [shape=box label="init()"];
  claim [shape=box label="claim()"];
  reserve [shape=box label="reserve(paths)"];
  work [shape=box label="Edit files"];
  done [shape=box label="done(id, msg)"];
  restart [shape=doublecircle label="Restart session"];
  side [shape=box label="add() side issue"];

  init -> claim;
  claim -> reserve;
  reserve -> work;
  work -> done;
  work -> side [style=dashed label="discovery"];
  side -> work;
  done -> restart;
}
```

## Rules

| Rule | Why |
|------|-----|
| `init()` is always first | All tools depend on workspace state |
| `reserve()` before editing | Prevents multi-agent file conflicts |
| Always include `desc` in `add()` | Context required for other agents |
| `done(id, msg)` with message | Msg communicates what was accomplished |
| Restart session after `done()` | Clean state for next task |
| `release()` when switching tasks | Prevents lock starvation |
| >2 min discovery → file as side issue | Keep tasks atomic |

## Quick Reference

### Core Tools

| Tool | Purpose | Key params |
|------|---------|------------|
| `init(ws?, team?, role?, leader?)` | Join workspace | `ws` must be inside the start workspace or `BEADS_ALLOWED_WS`; `start_tui` is deprecated; all-or-nothing |
| `claim()` | Atomically claim best ready task | Auto-filtered by role |
| `reclaim(id?)` | List / take over stale claims | Only abandoned claims are taken |
| `update(plan?, note?, check?)` | Plan + progress + acceptance | Write the plan before coding. Owner only |
| `batch(ops, queries?)` | Several tools in one call | Max 20 ops, max 10 writes; no `cleanup`/`doctor`/`reclaim`. With queries only matching chunks return |
| `resume()` | Where was I | After compaction or restart |
| `find(query, ref?)` | Search stored big output | Results >4 KB are stored, not returned; only your own |
| `reserve(paths, reason?, ttl?, mode?, region?)` | Lock files or globs | `src/auth/**`; `mode`: exclusive/shared, `region`: edit scope hint; 1-50 paths, `ttl` 1-3600 |
| `release(paths?)` | Unlock files | Empty = release all |
| `done(id, msg?)` | Complete task | Auto-releases your locks. Owner only |
| `add(title, desc, typ?, pri?, tags?)` | Create issue | Always include desc |
| `ls(status?)` | List issues | `ready` = no blockers |
| `show(id)` | Full issue details | |
| `msg(subj, body?, to?, global?)` | Send message | `global=true, to="all"` = broadcast; `to` = valid agent id or `all` |
| `inbox(n?, unread?)` | Check messages | SQLite-backed; read state is per agent |
| `search_messages(query, status?, limit?)` | FTS5 search messages | Only messages you can read |
| `ack_message(id, global?)` | Acknowledge message | Replies only if `ack_required`; `ambiguous` result: retry with `global` |
| `cleanup(days?, issues?)` / `doctor(repair?)` | Housekeeping | Not allowed in `batch`. `cleanup` also prunes mail older than `days`; mail is deleted on its own after 14 days (`BEADS_MAIL_RETENTION_DAYS`). `doctor` only checks unless `repair=true` |
| `status(include_agents?)` | Workspace overview | Teammate discovery |
| `sync(accept?, digest?)` | Flush DB to JSONL, import JSONL. A refused import carries a `digest`; after a person reads the diff, `accept=[ids], digest=<that digest>` imports exactly those ids and bytes | Not called by done(): call it before the session ends |

### Patterns

**Shared reservation (concurrent editing):**
```
reserve(paths=["src/app.py"], mode="shared", region="function parse_args")
```

**Side issue:**
```
add(title="Bug in auth", desc="Found during br-42", typ="bug", parent="br-42")
```

**Broadcast completion:**
```
done(id="br-10", msg="API endpoints ready")
msg(subj="API Ready", global=true, to="all")
```

**Search + acknowledge:**
```
search_messages(query="deploy")
ack_message(id=42)
```

**Blocked → switch:**
```
release()   # Free current locks
claim()     # Get different task
```

## Identity and Arguments

- Your agent id is `BEADS_AGENT` (default `agent-<pid>`, new on every restart). `done` and `update` only work on issues you own. After a restart keep the same `BEADS_AGENT`, or `reclaim()`.
- Arguments are strict: unknown names, wrong types or out-of-range values return `-32602` and nothing runs. Ids, team and role names use letters, digits, `.` `_` `-` only; no `..`, no leading `-`.
- `leader` and teams are not access controls. See `docs/THREAT-MODEL.md` in the beads-village repo.

## Red Flags

- Editing files without `reserve()` first
- Calling any tool before `init()`
- Creating issues without `desc`
- Forgetting `done()` (locks stay held)
- Not restarting session after `done()`
- Holding reservations across task switches

## Response Fields

`id`=Issue ID, `t`=title, `p`=priority(0-4), `s`=status, `f`=from, `b`=body, `tags`=role tags

## Priority

0=critical (production down), 1=high (blocking), 2=medium (default), 3=low, 4=backlog

## Roles

`fe`, `be`, `mobile`, `devops`, `qa` — used for `tags` in `add()` and `role` in `init()`
