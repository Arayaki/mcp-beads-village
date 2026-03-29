import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional


@dataclass
class MessageEnvelope:
    sender: str
    to: str
    subject: str
    body: str = ""
    timestamp: str = ""
    thread_id: str = ""
    importance: str = "normal"
    cc: List[str] = field(default_factory=list)
    ack_required: bool = False
    issue: str = ""
    workspace: str = ""


def create_envelope(
    subject: str,
    sender: str,
    to: str,
    body: str = "",
    thread_id: str = "",
    importance: str = "normal",
    cc: Optional[List[str]] = None,
    ack_required: bool = False,
    issue: str = "",
    workspace: str = "",
) -> MessageEnvelope:
    return MessageEnvelope(
        sender=sender,
        to=to,
        subject=subject,
        body=body,
        timestamp=datetime.now().isoformat(),
        thread_id=thread_id,
        importance=importance,
        cc=cc or [],
        ack_required=ack_required,
        issue=issue,
        workspace=workspace,
    )


def envelope_to_dict(env: MessageEnvelope) -> dict:
    return {
        "f": env.sender,
        "t": env.to,
        "s": env.subject,
        "b": env.body,
        "ts": env.timestamp,
        "thread": env.thread_id,
        "imp": env.importance,
        "cc": env.cc,
        "ack_required": env.ack_required,
        "issue": env.issue,
        "ws": env.workspace,
    }


def cleanup_messages(days: int, directory: str) -> dict:
    cutoff = time.time() - (days * 86400)
    deleted = 0

    try:
        for fname in os.listdir(directory):
            if not fname.endswith(".json") or fname.startswith("."):
                continue
            ts_part = fname.split("_")[0]
            try:
                file_ts = float(ts_part)
            except ValueError:
                continue
            if file_ts < cutoff:
                try:
                    os.remove(os.path.join(directory, fname))
                    deleted += 1
                except OSError:
                    pass
    except OSError:
        pass

    return {"deleted": deleted}
