import json
import os
import uuid
from datetime import datetime
from typing import List

from .. import state as _state
from ..state import AGENT, S, global_mail_dir, mail_dir
from ..helpers import j


async def send_msg(
    subj: str,
    body: str = "",
    to: str = "all",
    thread_id: str = "",
    importance: str = "normal",
    global_broadcast: bool = False,
) -> dict:
    """Send message to other agents.

    Args:
        subj: Message subject
        body: Message body
        to: Recipient ('all' for broadcast, or specific agent ID)
        thread_id: Thread ID for grouping messages
        importance: 'low', 'normal', or 'high'
        global_broadcast: If True, send to global mail hub (visible to ALL agents across ALL workspaces)
    """
    msg = {
        "f": AGENT,
        "t": to,
        "s": subj,
        "b": body,
        "ts": datetime.now().isoformat(),
        "thread": thread_id or S.issue or "",
        "imp": importance,
        "issue": S.issue,
        "ws": _state.WS,
    }
    ts = datetime.now().timestamp()
    unique = uuid.uuid4().hex[:6]

    target_dir = global_mail_dir() if global_broadcast else mail_dir()
    p = os.path.join(target_dir, f"{ts:.6f}_{unique}.json")

    with open(p, "w", encoding="utf-8") as f:
        json.dump(msg, f)

    return {"sent": 1, "global": global_broadcast}


async def recv_msgs(
    n: int = 5, unread_only: bool = False, include_global: bool = True
) -> List[dict]:
    """Receive messages from other agents.

    Args:
        n: Maximum messages to return
        unread_only: Only return unread messages
        include_global: Also check global mail hub for cross-workspace messages
    """
    msgs = []

    dirs_to_check = [mail_dir()]
    if include_global:
        dirs_to_check.append(global_mail_dir())

    for d in dirs_to_check:
        read_file = os.path.join(d, f".read_{AGENT}")
        read_ts = 0.0

        if os.path.exists(read_file):
            try:
                with open(read_file, encoding="utf-8") as f:
                    read_ts = float(f.read().strip())
            except (OSError, ValueError):
                read_ts = 0.0

        try:
            files = sorted(os.listdir(d))
            for fname in files[-50:]:
                if not fname.endswith(".json") or fname.startswith("."):
                    continue
                try:
                    fp = os.path.join(d, fname)
                    with open(fp, encoding="utf-8") as file:
                        m = json.load(file)

                    if m.get("t") not in ["all", AGENT]:
                        continue

                    if unread_only:
                        ts_part = fname.replace(".json", "").split("_")[0]
                        try:
                            file_ts = float(ts_part)
                            if file_ts <= read_ts:
                                continue
                        except ValueError:
                            pass

                    if d == global_mail_dir():
                        m["_global"] = True

                    msgs.append(m)
                except (json.JSONDecodeError, OSError):
                    pass
        except OSError:
            pass

        if msgs:
            try:
                with open(read_file, "w", encoding="utf-8") as f:
                    f.write(str(datetime.now().timestamp()))
            except OSError:
                pass

    msgs.sort(key=lambda x: x.get("ts", ""))
    return msgs[-n:]


async def tool_msg(args: dict) -> str:
    """Send message to other agents."""
    subj = args.get("subj", "")
    if not subj:
        return j({"error": "subj required"})

    body = args.get("body", "")
    to = args.get("to", "all")
    thread_id = args.get("thread", S.issue or "")
    importance = args.get("importance", "normal")
    global_broadcast = args.get("global", False)

    result = await send_msg(subj, body, to, thread_id, importance, global_broadcast)

    return j({"ok": 1, "global": global_broadcast})


async def tool_inbox(args: dict) -> str:
    """Get messages from other agents."""
    n = args.get("n", 5)
    unread = args.get("unread", False)
    include_global = args.get("global", True)

    msgs = await recv_msgs(n, unread, include_global)

    items = [
        {
            "f": m.get("f", ""),
            "s": m.get("s", ""),
            "b": m.get("b", "")[:100],
            "ts": m.get("ts", ""),
            "imp": m.get("imp", "normal"),
            "ws": m.get("ws", ""),
            "global": m.get("_global", False),
        }
        for m in msgs
    ]

    return j(items)
