"""MCP resources: workflow guides agents read on demand.

Keeping the long guidance here (instead of in every tool description) keeps
tools/list small; agents fetch a guide only when they need it.
"""

WORKFLOW_OVERVIEW = """# Beads Village workflow

One task = one session = one small, reviewable change.

1. init(role?, team?, leader?)        join the workspace (always first)
2. claim()                            atomically take the best ready task
3. update(plan="...")                 write the plan BEFORE coding
4. reserve(paths=["src/x/**"])        lock files or globs before editing
5. work; update(note=..., check=[1])  log progress, tick acceptance items
6. done(msg="what changed")           closes only when acceptance is met
7. restart the session for the next task

Save turns: batch(ops=[{tool:"init"},{tool:"claim"},{tool:"reserve",args:{paths:[...]}}])
Gather + ask in one call: batch(ops=[show x-1, show x-2], queries=["blocked by"])

Save context: any result over 4 KB is stored in a local index, not returned.
You get the best-matching chunks (pass intent="what you need"), a ref, and
find(query, ref) for the rest. full=true returns everything.
Lost your place (compaction, restart)? resume() gives a 2 KB state block.

Stuck work: reclaim() lists stale claims; reclaim(id) takes over an
abandoned one (owner offline, no live lock). Never duplicate it.

Arguments are strict: unknown names, wrong types and out-of-range values fail
with -32602 and nothing runs.

Read next: beads://workflow/task-creation, beads://workflow/coordination
"""

TASK_CREATION = """# Creating tasks

- add(title, desc, ac=[...]) : title is an action, desc says why/what/where,
  ac is a checklist that defines done.
- Keep each task small enough for one session and one review.
- tags=["be"] routes work to agents with that role; untagged = anyone.
- deps=["blocks:ID"] orders work; parent=ID links found-along-the-way work.
- Side work found mid-task (>2 min): add(..., typ="bug"), keep going.
"""

COORDINATION = """# Coordinating with other agents

- reservations() before touching new files; reserve() is exclusive by
  default. mode="shared" + region="lines 50-120" lets agents share a file.
- Globs: "src/auth/**" blocks every file under src/auth; disjoint globs
  (src/api/** vs src/auth/**) do not conflict.
- On conflict: wait, msg(to=holder), or claim() something else.
- inbox() hides your own and low-importance notices; inbox(all=true) shows all.
- msg(global=true, to="all") reaches every workspace in the team.
- done() and update() only work on issues you own (the br assignee set by claim). Your id is
  BEADS_AGENT; agent-<pid> changes on every restart, so set BEADS_AGENT to keep ownership, or
  use reclaim().
- Teams are separate namespaces, not an access boundary.
- reserve(): 1-50 paths, ttl 1-3600 s, max 100 locks per agent. On "lock busy, try again", retry.
- batch(): max 10 write ops; cleanup, doctor, reclaim are not allowed inside it.
- ack_message(id): if the id exists in both mailboxes you get ambiguous; retry with global=true
  or false.
"""

RESOURCES = {
    "beads://workflow/overview": ("Workflow overview", WORKFLOW_OVERVIEW),
    "beads://workflow/task-creation": ("Creating good tasks", TASK_CREATION),
    "beads://workflow/coordination": ("Locks, messages, teams", COORDINATION),
}


def list_resources() -> list:
    return [
        {"uri": uri, "name": name, "mimeType": "text/markdown"}
        for uri, (name, _) in RESOURCES.items()
    ]


def read_resource(uri):
    """`uri` comes off the wire: anything but a known string is "not found"
    (an unhashable value must not reach the dict lookup)."""
    item = RESOURCES.get(uri) if isinstance(uri, str) else None
    if item is None:
        return None
    return [{"uri": uri, "mimeType": "text/markdown", "text": item[1]}]
