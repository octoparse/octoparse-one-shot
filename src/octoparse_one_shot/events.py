"""Decode Cloud Agent event envelopes shared by SSE and paginated history."""

from collections.abc import Iterator
import json
import re
from threading import Event
from typing import Any, BinaryIO


MAX_FRAME = 1024 * 1024
TURN_END = {"TurnCompleted", "TurnFailed", "TurnCancelled", "TurnTimedOut"}
MILESTONES = TURN_END | {
    "TurnStarted", "TurnPromptAppended", "MessageStarted", "MessageCompleted",
    "ToolStarted", "ToolCompleted",
}


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value) is not None


def parse_events(source: BinaryIO, stop: Event | None = None) -> Iterator[dict]:
    """Read complete UTF-8 SSE records, ignoring heartbeats and bad frames."""
    data: list[bytes] = []
    event_id = kind = b""
    size = 0
    first = True
    while stop is None or not stop.is_set():
        line = source.readline(MAX_FRAME + 1)
        if not line:
            return  # Never commit an unterminated event on a broken connection.
        if len(line) > MAX_FRAME:
            raise ValueError("SSE line too large")
        if first:
            line = line.removeprefix(b"\xef\xbb\xbf")
            first = False
        line = line.rstrip(b"\r\n")
        if not line:
            if data:
                try:
                    obj = json.loads(b"\n".join(data).decode("utf-8"))
                    if isinstance(obj, dict):
                        obj.setdefault("eventId", event_id.decode("utf-8"))
                        obj.setdefault("type", kind.decode("utf-8"))
                        yield obj
                except (ValueError, RecursionError):
                    pass
            data.clear()
            event_id = kind = b""
            size = 0
            continue
        if line.startswith(b":"):
            continue
        size += len(line)
        if size > MAX_FRAME:
            raise ValueError("SSE record too large")
        field, _, value = line.partition(b":")
        value = value.removeprefix(b" ")
        if field == b"data":
            data.append(value)
        elif field == b"id":
            event_id = value
        elif field == b"event":
            kind = value


def history(client: Any, task_id: str, after: str | None = None) -> Iterator[dict]:
    """Follow advancing history cursors, including the legacy list response."""
    while True:
        page = client.event_history(task_id, after=after) if after else client.event_history(task_id)
        rows = page.get("events", page.get("items", [])) if isinstance(page, dict) else page
        if not isinstance(rows, list) or not rows:
            return
        for row in rows:
            if isinstance(row, dict) and row.get("taskId", task_id) == task_id:
                yield row
        cursor = page.get("nextCursor") if isinstance(page, dict) else None
        if not valid_id(cursor) or (after and cursor <= after) or page.get("hasMore") is False:
            return
        after = cursor


def payload(event: dict) -> dict:
    value = event.get("data", event.get("payload", event))
    return value if isinstance(value, dict) else {}


def message_text(event: dict) -> str:
    body = payload(event)
    content = body.get("content")
    if isinstance(content, list):
        return "\n".join(block["text"] for block in content if isinstance(block, dict)
                         and block.get("type") == "text" and isinstance(block.get("text"), str)).strip()
    for key in ("content", "text", "message"):
        if isinstance(body.get(key), str) and body[key].strip():
            return body[key].strip()
    return ""


def latest_message(events: Iterator[dict]) -> str | None:
    messages = []
    summary = None
    for event in events:
        kind = event.get("type")
        if kind == "TurnStarted":
            messages.clear()
            summary = None
        elif kind == "MessageCompleted":
            if text := message_text(event):
                messages.append(text)
        elif kind == "TurnCompleted":
            output = payload(event).get("structured_output")
            if isinstance(output, dict) and isinstance(output.get("message"), str):
                summary = output["message"]
    return "\n".join(messages) or summary or None
