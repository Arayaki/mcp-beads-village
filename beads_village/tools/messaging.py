"""Messaging tools — SQLite-backed with FTS5 search and ack tracking."""

import logging
import os
import sqlite3
from datetime import datetime
from typing import List, Optional

from .. import safety
from .. import state as _state
from ..state import AGENT, S, mail_dir, global_mail_dir, mail_db_path, global_mail_db_path
from ..helpers import j
from ..messaging import (
    MessageEnvelope,
    addressed_to,
    auto_prune,
    create_envelope,
    envelope_to_dict,
    send_message,
    recv_messages,
    ack_message as _ack_message,
    search_messages as _search_messages,
    migrate_json_to_sqlite,
)


_log = logging.getLogger(__name__)


def _ensure_migrated(db_path: str, json_dir: str):
    """Run one-time import of legacy .mail/*.json files (as unverified messages)."""
    # refuse a symlinked .mail before listing or moving anything in it
    safety.private_dir(json_dir, under=os.path.dirname(os.path.abspath(json_dir)))
    migrated_marker = os.path.join(json_dir, ".migrated")
    if os.path.lexists(migrated_marker):
        return
    json_files = [f for f in os.listdir(json_dir)
                  if f.endswith(".json") and not f.startswith(".")] if os.path.isdir(json_dir) else []
    if json_files:
        result = migrate_json_to_sqlite(json_dir, db_path)
        # Write marker so we don't re-scan. write_atomic replaces a symlink
        # instead of following it, so a hostile `.migrated` link in the repo
        # cannot make us overwrite another file.
        try:
            safety.write_atomic(
                migrated_marker, f"migrated={result['migrated']} skipped={result['skipped']}\n"
            )
        except OSError:
            pass


def _open_mailbox(db_path: str, json_dir: str):
    """Make a mailbox ready for use: legacy import, then the throttled retention prune.
    Pruning never raises (messaging.auto_prune), so it cannot fail the tool call."""
    _ensure_migrated(db_path, json_dir)
    auto_prune(db_path)


async def send_msg(
    subj: str,
    body: str = "",
    to: str = "all",
    thread_id: str = "",
    importance: str = "normal",
    global_broadcast: bool = False,
    cc: Optional[List[str]] = None,
    ack_required: bool = False,
) -> dict:
    db = global_mail_db_path() if global_broadcast else mail_db_path()
    json_dir = global_mail_dir() if global_broadcast else mail_dir()
    _open_mailbox(db, json_dir)

    return send_message(
        db_path=db,
        sender=AGENT,
        subject=subj,
        body=body,
        to=to,
        cc=cc,
        thread_id=thread_id or S.issue or "",
        importance=importance,
        ack_required=ack_required,
        workspace=_state.WS,
        is_global=global_broadcast,
    )


async def recv_msgs(
    n: int = 5,
    unread_only: bool = False,
    include_global: bool = True,
    thread: str = "",
    warn: bool = False,
) -> List[dict]:
    all_msgs: List[dict] = []
    warnings: List[dict] = []

    def unavailable(which: str, exc: Exception) -> None:
        # One unsafe or unreadable mailbox (symlinked dir, bad DB file) must not
        # hide the other one. With warn=True the agent is told, as a message
        # from "!system" (not a valid agent id, so nobody can send as it).
        _log.warning("%s mailbox unavailable (%s)", which, type(exc).__name__)
        if warn:
            warnings.append({"id": None, "f": "!system", "s": f"warning: {which} mailbox unavailable (unsafe or unreadable)",
                             "b": "", "ts": datetime.now().isoformat(), "imp": "high"})

    # Local workspace messages
    try:
        local_db = mail_db_path()
        _open_mailbox(local_db, mail_dir())
        all_msgs.extend(recv_messages(local_db, AGENT, n=n, unread_only=unread_only, thread=thread))
    except (safety.SafetyError, OSError, sqlite3.Error) as exc:
        unavailable("workspace", exc)

    # Global (team-level) messages
    if include_global:
        try:
            global_db = global_mail_db_path()
            _open_mailbox(global_db, global_mail_dir())
            globl = recv_messages(global_db, AGENT, n=n, unread_only=unread_only, thread=thread)
            for m in globl:
                m["global"] = True
            all_msgs.extend(globl)
        except (safety.SafetyError, OSError, sqlite3.Error) as exc:
            unavailable("team", exc)

    # Sort by timestamp and return last N
    all_msgs.sort(key=lambda x: x.get("ts", ""))
    return all_msgs[-n:] + warnings


async def tool_msg(args: dict) -> str:
    subj = args.get("subj", "")
    if not subj:
        return j({"error": "subj required"})

    body = args.get("body", "")
    to = args.get("to", "all")
    thread_id = args.get("thread", S.issue or "")
    importance = args.get("importance", "normal")
    global_broadcast = args.get("global", False)
    cc = args.get("cc", [])
    ack_required = args.get("ack_required", False)

    result = await send_msg(
        subj, body, to, thread_id, importance, global_broadcast, cc, ack_required
    )

    return j({"ok": 1, "id": result.get("id"), "global": global_broadcast})


async def tool_inbox(args: dict) -> str:
    """Recent messages for this agent, noise removed by default.

    Drops: messages this agent sent, the same message seen in both the local
    and team mailbox, and low-importance lock notices. all=true keeps them.
    """
    n = args.get("n", 5)
    unread = args.get("unread", False)
    include_global = args.get("global", True)
    thread = args.get("thread", "")
    show_all = bool(args.get("all", False))

    # Over-fetch so filtering still leaves n messages.
    msgs = await recv_msgs(n if show_all else n * 4, unread, include_global, thread, warn=True)

    items = []
    seen = set()
    for m in msgs:
        sender = m.get("f", "")
        imp = m.get("imp", "normal")
        if not show_all:
            if sender == AGENT or imp == "low":
                continue
            key = (sender, m.get("s", ""), m.get("b", ""))
            if key in seen:
                continue
            seen.add(key)
        item = {
            "id": m.get("id"),
            "f": sender,
            "s": m.get("s", ""),
            "b": m.get("b", "")[:100],
            "ts": m.get("ts", ""),
        }
        if imp != "normal":
            item["imp"] = imp
        for flag in ("global", "acked"):
            if m.get(flag):
                item[flag] = True
        if m.get("ws") and m.get("ws") != _state.WS:
            item["ws"] = m["ws"]
        items.append(item)

    return j(items[-n:])


async def tool_search_messages(args: dict) -> str:
    """FTS5 search across message subjects and bodies."""
    query = args.get("query", "")
    if not query:
        return j({"error": "query required"})

    status = args.get("status", "all")
    limit = args.get("limit", 10)

    db = mail_db_path()
    _open_mailbox(db, mail_dir())

    results = _search_messages(db, query, status=status, agent=AGENT, limit=limit)
    return j(results)


async def tool_ack_message(args: dict) -> str:
    """Acknowledge a message by ID.

    Ids are per database, so the same id can exist in the workspace mailbox
    and in the team mailbox. With `global` omitted: if only one of them holds
    a message with that id addressed to this agent, that one is acked; if both
    do, nothing is acked and the result says so (retry with global=true/false).
    """
    msg_id = args.get("id")
    if msg_id is None:
        return j({"error": "id required"})

    try:
        msg_id = int(msg_id)
    except (ValueError, TypeError):
        return j({"error": "id must be integer"})

    local_db = mail_db_path()
    _open_mailbox(local_db, mail_dir())
    global_db = global_mail_db_path()
    _open_mailbox(global_db, global_mail_dir())
    dbs = {"local": local_db, "global": global_db}

    which = args.get("global")
    if which is None:
        matches = [name for name, db in dbs.items() if addressed_to(db, msg_id, AGENT)]
        if len(matches) == 2:
            return j(
                {
                    "acked": False,
                    "ambiguous": True,
                    "message_id": msg_id,
                    "matches": matches,
                    "hint": "Both mailboxes have a message with this id for you. "
                    "Retry with global=true (team) or global=false (workspace).",
                }
            )
        which_name = matches[0] if matches else "local"
    else:
        which_name = "global" if which else "local"

    result = _ack_message(dbs[which_name], msg_id, AGENT)
    result["global"] = which_name == "global"
    return j(result)
