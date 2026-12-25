"""Follow Cloud Agent progress while keeping status and export authoritative."""

from collections.abc import Callable
from http.client import HTTPException
from pathlib import Path
from queue import Empty, Full, Queue
import re
from threading import Event, Thread
import time
from typing import Any

from .advice import access_reason, report_outcome, report_restriction
from .client import ApiError, TransportError
from .events import MILESTONES, TURN_END, history, message_text, payload, valid_id
from .preview import final_sample, watch
from .state import checkpoint as save_checkpoint, read_state
from .workflow import refresh


FINISHED = {"complete", "partial", "empty", "failed", "cancelled", "waiting_for_user",
            "reply_unknown", "turn_blocked"}
STREAM_ERRORS = (ApiError, TransportError, OSError, HTTPException, ValueError)


def _listen(client: Any, task: str, turn: str | None, cursor: str | None,
            stop: Event, queue: Queue) -> None:
    """Single producer. Never write run state or perform task mutations here."""
    def put(item: dict) -> None:
        while not stop.is_set():
            try:
                queue.put(item, timeout=0.2)
                return
            except Full:
                continue

    def accept(event: dict, source: str) -> None:
        nonlocal cursor
        if not isinstance(event, dict) or event.get("taskId", task) != task:
            return
        event_id = event.get("eventId")
        if not valid_id(event_id) or (cursor and event_id <= cursor):
            return
        cursor = event_id
        if turn and event.get("turnId") and event["turnId"] != turn:
            return
        kind = event.get("type")
        if not isinstance(kind, str) or kind not in MILESTONES:
            return
        # Never forward prompts, tool inputs/outputs, raw message blocks or deltas.
        item = {"status": "progress", "source": source, "eventId": event_id, "type": kind}
        if kind in ("ToolStarted", "ToolCompleted"):
            name = payload(event).get("tool_name")
            if isinstance(name, str) and re.fullmatch(r"[\w.:-]{1,100}", name):
                item["toolName"] = name
        secret = getattr(client, "api_key", None)
        if isinstance(secret, str) and secret and any(secret in field for field in item.values()):
            return
        if (kind in ("MessageCompleted", "TurnFailed", "TurnCompleted")
                and (source == "stream" or (turn and event.get("turnId") == turn))):
            body = payload(event)
            summary = body.get("structured_output")
            reason = access_reason(message_text(event), body.get("failureKind"), body.get("failureMessage"),
                                   summary.get("message") if isinstance(summary, dict) else None)
            if reason:
                item["siteAccessReason"] = reason
        put(item)

    if hasattr(client, "event_history"):
        try:
            for event in history(client, task, cursor):
                if stop.is_set():
                    return
                accept(event, "history")
        except STREAM_ERRORS:
            pass  # Delayed or unavailable history must not disable live progress.

    delay = 1
    while not stop.is_set():
        previous = cursor
        try:
            for event in client.stream_events(task, cursor, stop=stop):
                if stop.is_set():
                    return
                accept(event, "stream")
        except STREAM_ERRORS as exc:
            if isinstance(exc, ApiError) and exc.status in (400, 401, 403, 404, 405):
                put({"status": "polling", "reason": "stream_unavailable"})
                return
        if stop.is_set():
            return
        if cursor != previous:
            delay = 1
        put({"status": "polling", "reason": "stream_disconnected"})
        if stop.wait(delay):
            return
        delay = min(delay * 2, 30)


def resume(client: Any, state_path: Path, timeout: float, interval: float,
           report: Callable[[dict], None] | None = None, *,
           preview: Callable[[dict], None] | None = None) -> dict:
    """One foreground writer. A stalled SSE connection cannot delay a status poll."""
    deadline = time.monotonic() + timeout
    if preview:
        previous = read_state(state_path)
        if previous["status"] in ("complete", "partial") or previous.get("exportStatus") == "exported":
            preview = None  # Reopening a finished run must not replay its samples.
    state = refresh(client, state_path)
    queue = Queue(maxsize=128)
    stop = Event()
    stop_preview = Event()
    preview_state = state.copy()
    worker = None
    polling = False
    next_check = time.monotonic() + interval
    try:
        if preview and state["status"] not in FINISHED and time.monotonic() < deadline:
            Thread(target=watch, daemon=True, args=(
                client, preview_state, interval, stop_preview, queue,
            )).start()
        while state["status"] not in FINISHED and time.monotonic() < deadline:
            if state["status"] != "running":
                stop.set()
            elif report and worker is None and hasattr(client, "stream_events"):
                cursor = state.get("lastEventId")
                pending = state.get("pendingTurn", {})
                turn = (pending.get("turnId") if pending.get("append") is False
                        else state.get("turnId"))
                worker = Thread(target=_listen, daemon=True, args=(
                    client, state["taskId"], turn,
                    cursor if valid_id(cursor) else None, stop, queue,
                ))
                worker.start()

            wait = max(0, min(next_check, deadline) - time.monotonic())
            if not preview and (worker is None or stop.is_set()):
                time.sleep(wait)
            elif wait > 0:
                try:
                    item = queue.get(timeout=wait)
                except Empty:
                    pass
                else:
                    if isinstance(item, tuple):
                        checkpoint, update = item
                        if update is not None:
                            preview(update)
                        state = save_checkpoint(state_path, preview=checkpoint)
                        preview_state["spec"] = state["spec"]
                        continue
                    if stop.is_set():
                        continue
                    if item["status"] == "polling":
                        if polling:
                            continue
                        polling = True
                        report(item)
                    else:
                        polling = False
                        state = save_checkpoint(state_path, lastEventId=item["eventId"])
                        preview_state["spec"] = state["spec"]
                        if reason := item.pop("siteAccessReason", None):
                            report_restriction(state_path, report, reason)
                        report(item)
                        if item["type"] not in TURN_END:
                            continue
                    # A turn ending or a dropped connection only prompts a status check.
            state = refresh(client, state_path)
            preview_state["spec"] = state["spec"]
            next_check = time.monotonic() + interval
    finally:
        stop.set()
        stop_preview.set()
    if report:
        report_outcome(state, state_path, report)
    if preview and (state["status"] in ("complete", "partial") or state.get("exportStatus") == "exported"):
        sample = final_sample(state, getattr(client, "api_key", ""))
        if sample:
            preview(sample)
    return state
