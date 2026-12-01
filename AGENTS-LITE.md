# Beads Village MCP - Quick Reference

> Backend: `br` (beads_rust).

## Workflow

```
# Leader: init(team, leader=true) → add(title, tags=["role"]) → assign(id, role) → monitor
# Worker: init(team, role="fe") → claim() → reserve(paths) → work → done(id, msg?) → restart
```

## Tools (34)

### Lifecycle
- `init(ws?, team?, role?, leader?, start_tui?)` — Join workspace (ALWAYS FIRST; `start_tui` is deprecated no-op). `ws` must be inside the start workspace or `BEADS_ALLOWED_WS`; on any failure nothing changes
- `claim()` — Atomically claim the best ready task (auto-filtered by role)
- `reclaim(id?)` — List stale claims, or take over an abandoned one
- `update(id?, plan?, note?, check?, ac?)` — Plan, notes, tick acceptance items (owner only)
- `batch(ops, queries?)` — Run several tools in one call (max 20 ops, max 10 writes; no `cleanup`/`doctor`/`reclaim`); with queries only matching chunks return
- `find(query, ref?)` — Search your own output that was kept out of context (results >4 KB are stored)
- `resume()` — 2 KB "where was I" after compaction/restart
- `done(id, msg?)` — Complete task, auto-releases files (msg optional but strongly recommended). Owner only

### Issues
- `add(title, desc?, typ?, pri?, tags?, parent?, deps?)` — Create issue
- `assign(id, role, notify?)` — Assign to role (leader by convention; `leader` is self-granted, not a security check)
- `ls(status?, limit?, offset?)` — List issues (open/closed/ready/in_progress/all)
- `show(id)` — Get issue details

### File Locking
- `reserve(paths, reason?, ttl?, mode?, region?)` — Lock before editing; paths may be globs like `src/auth/**` (mode: exclusive/shared, region: edit scope hint; 1-50 paths, ttl 1-3600 s, max 100 locks per agent; a pattern must start at a literal directory: `src/**/*.py` is fine, `**/*.py`, `*/x` and `**` are refused)
- `release(paths?)` — Unlock (empty=all)
- `reservations()` — Check active locks (shows mode/region)

### Messaging
- `msg(subj, body?, to?, global?, cc?, thread?, ack_required?, importance?)` — Send/broadcast (`to` = agent id or `all`)
- `inbox(n?, unread?, global?, thread?)` — Check messages (read state is per agent)
- `search_messages(query, status?, limit?)` — FTS5 search across messages you can read
- `ack_message(id, global?)` — Acknowledge a message (replies only if `ack_required`). If the id exists in both mailboxes you get `ambiguous`: retry with `global=true|false`

### Status & Maintenance
- `status(include_agents?, include_bv?)` — Workspace overview + teammate discovery
- `sync(accept?, digest?)` — Flush DB to JSONL and import JSONL. Every write tool (`add`, `claim`, `update`, `done`, `assign`, `reclaim`, `defer`, `undefer`) answers `warn` ("not yet in .beads/issues.jsonl") when a pull blocked the export: call `sync()`, after `done` before the session ends. A JSONL change to a claimed issue is refused (`ids` named); the refusal carries a `digest` of the JSONL it judged; after review (read the diff after the refusal) `accept=[ids], digest=<that digest>` imports exactly those ids and those bytes (both are required together; if a claimed issue would change and the file changed since, it is refused again with its new digest; not for an agent that holds a claim)
- `cleanup(days?, issues?)` — Prune stored output, mail (both mailboxes; `mail_pruned`) and expired locks older than `days`; `issues=true` also deletes old closed issues. Mail is also deleted on its own after 14 days; unacked `ack_required` mail waits up to 4x that
- `doctor(verbose?, repair?)` — Check database; `repair=true` rebuilds it

### Dashboard & Graph (requires bv)
- `village_tui()` — TUI dashboard
- `bv_insights()` / `bv_plan()` / `bv_priority(limit?)` / `bv_diff(since?, as_of?)`

### Extra br Tools
- `search(query, status?, label?, limit?)` — Full-text search
- `stale(days?, status?)` — Find stale issues
- `changelog(since?, since_tag?)` — Generate changelog
- `graph(issue?, all?, compact?)` — Dependency graph
- `defer(ids, until?)` / `undefer(ids)` — Schedule for later (owner only: refused if any id is claimed by another agent)

## Quick Facts

**Identity**: your agent id is `BEADS_AGENT` (default `agent-<pid>`, new on every restart). Keep it stable or you cannot `done`/`update` your own earlier claims (use `reclaim()`).
**Arguments are strict**: unknown args, wrong types and out-of-range values fail with `-32602` and change nothing. Ids/team/role: letters, digits, `. _ -`, no `..`, no leading `-`.
**Teams** are separate namespaces, not an access boundary ([threat model](docs/THREAT-MODEL.md)).
**Env**: `BEADS_AGENT`, `BEADS_WS`, `BEADS_TEAM`, `BEADS_ALLOWED_WS`, `BEADS_ALLOW_ANY_WS=1`, `BEADS_VILLAGE_BASE`, `BEADS_BV`, `BEADS_MAIL_RETENTION_DAYS` (table in AGENTS.md).

**Types**: task (default), bug, feature, epic, chore
**Priority**: 0=critical, 1=high, 2=medium (default), 3=low, 4=backlog
**Roles**: `fe`, `be`, `mobile`, `devops`, `qa`
**Response fields**: `id`=ID, `t`=title, `p`=priority(0-4), `s`=status, `f`=from, `b`=body, `ts`=timestamp, `ws`=workspace, `team`=team, `role`=agent role, `leader`=bool, `tags`=role tags, `global`=from team hub, `imp`=importance

## Rules

1. Always `init()` first — everything else fails without it
2. Always `reserve()` before editing files
3. Always include `desc` when creating issues
4. `release()` before switching tasks
5. File side-issues with `add()` for work >2min
6. Restart session after `done()`

## Example

```python
# Leader
init(team="proj", leader=true)
add(title="Login API", tags=["be"])
add(title="Login form", tags=["fe"])

# Worker
init(team="proj", role="be")
claim()  # Gets "Login API" (auto-filtered)
reserve(paths=["src/auth.py"], reason="br-42")
[implement]
done(id="br-42", msg="JWT auth implemented")
msg(subj="API Ready", body="POST /auth/login live", global=true, to="all")
```
