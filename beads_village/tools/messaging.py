import json
import os
import uuid
from datetime import datetime
from typing import List, Optional

from .. import state as _state
from ..state import AGENT, S, global_mail_dir, mail_dir
from ..helpers import j
from ..messaging import (
    MessageEnvelope,
    cleanup_messages,
    create_envelope,
    envelope_to_dict,
)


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
    env = create_envelope(
        subject=subj,
        sender=AGENT,
        to=to,
        body=body,
        thread_id=thread_id or S.issue or "",
        importance=importance,
        cc=cc,
        ack_required=ack_required,
        issue=S.issue or "",
        workspace=_state.WS,
    )

    msg = envelope_to_dict(env)
    ts = datetime.now().timestamp()
    unique = uuid.uuid4().hex[:6]

    target_dir = global_mail_dir() if global_broadcast else mail_dir()
    p = os.path.join(target_dir, f"{ts:.6f}_{unique}.json")

    with open(p, "w", encoding="utf-8") as f:
        json.dump(msg, f)

    return {"sent": 1, "global": global_broadcast}


_AUTO_CLEANUP_DAYS = 7  # auto-delete messages older than 7 days on inbox read


async def recv_msgs(
    n: int = 5,
    unread_only: bool = False,
    include_global: bool = True,
    thread: str = "",
) -> List[dict]:
    msgs = []

    dirs_to_check = [mail_dir()]
    if include_global:
        dirs_to_check.append(global_mail_dir())

    # Auto-cleanup old messages (like reservations auto-expire)
    for d in dirs_to_check:
        cleanup_messages(days=_AUTO_CLEANUP_DAYS, directory=d)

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

                    if thread and m.get("thread", "") != thread:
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

    await send_msg(
        subj, body, to, thread_id, importance, global_broadcast, cc, ack_required
    )

    return j({"ok": 1, "global": global_broadcast})


async def tool_inbox(args: dict) -> str:
    n = args.get("n", 5)
    unread = args.get("unread", False)
    include_global = args.get("global", True)
    thread = args.get("thread", "")

    msgs = await recv_msgs(n, unread, include_global, thread)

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
