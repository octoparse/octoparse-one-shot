"""Dataset task lifecycle. Network calls are injected for offline testing."""

import json
from pathlib import Path
from typing import Any

from .client import ApiError
from .export import download_pages, export_rows
from .spec import CollectionSpec, load_spec
from .state import read_state, write_state


class WorkflowError(RuntimeError):
    pass


def start(client: Any, spec_path: Path, state_path: Path, output_path: Path) -> dict[str, Any]:
    spec = load_spec(spec_path)
    if state_path.exists():
        raise WorkflowError("state file already exists; use resume instead of creating another task")
    raw_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    state = {
        "stateVersion": 1,
        "status": "submitting",
        "taskId": None,
        "turnId": None,
        "lotNo": None,
        "spec": raw_spec,
        "outputPath": str(output_path.resolve()),
        "pageIndex": 0,
        "nextOffset": 0,
        "downloadComplete": False,
    }
    write_state(state_path, state)
    try:
        response = client.create_dataset(spec.prompt())
    except Exception as exc:
        state["status"] = "creation_rejected" if isinstance(exc, ApiError) and exc.status < 500 else "creation_unknown"
        write_state(state_path, state)
        raise
    if not isinstance(response, dict) or not response.get("taskId"):
        state["status"] = "creation_unknown"
        write_state(state_path, state)
        raise WorkflowError("create response has no taskId; inspect account before retrying")
    state["taskId"] = str(response["taskId"])
    state["turnId"] = response.get("turnId")
    state["status"] = "running"
    write_state(state_path, state)
    return state


def refresh(client: Any, state_path: Path) -> dict[str, Any]:
    state = read_state(state_path)
    if not state.get("taskId"):
        raise WorkflowError("creation outcome is unknown; inspect Octoparse before retrying")
    if state["status"] in ("complete", "partial", "cancelled"):
        return state
    if state.get("lotNo"):
        return _finish_export(client, state_path, state)
    result = client.status(state["taskId"])
    if not isinstance(result, dict):
        raise WorkflowError("status response is not an object")
    stage = result.get("stage")
    state["agentStage"] = stage
    if stage == "Answered":
        state["status"] = "waiting_for_user"
        history = client.event_history(state["taskId"])
        state["agentMessage"] = _latest_message(history)
        write_state(state_path, state)
        return state
    if stage in ("Failed", "Cancelled"):
        state["status"] = "failed" if stage == "Failed" else "cancelled"
        state["failureKind"] = result.get("failureKind")
        write_state(state_path, state)
        return state
    if stage != "Completed":
        state["status"] = "running"
        write_state(state_path, state)
        return state
    executions = client.executions(state["taskId"])
    items = _executions(executions)
    if not items:
        state["status"] = "waiting_for_data_lot"
        write_state(state_path, state)
        return state
    latest = items[-1]
    lot = latest.get("dataLot")
    if not lot:
        state["status"] = "empty"
        write_state(state_path, state)
        return state
    if not isinstance(lot, dict):
        raise WorkflowError("invalid dataLot in execution")
    if not lot.get("endedAt"):
        state["status"] = "waiting_for_data_lot"
        write_state(state_path, state)
        return state
    if not lot.get("lotNo"):
        raise WorkflowError("finished dataLot has no lotNo")
    state["lotNo"] = str(lot["lotNo"])
    state["status"] = "exporting"
    write_state(state_path, state)
    return _finish_export(client, state_path, state)


def send_reply(client: Any, state_path: Path, message: str) -> dict[str, Any]:
    state = read_state(state_path)
    if state["status"] != "waiting_for_user":
        raise WorkflowError("task is not waiting for a reply")
    if not message.strip():
        raise WorkflowError("reply must not be empty")
    state["status"] = "reply_unknown"
    write_state(state_path, state)
    result = client.reply(state["taskId"], message.strip())
    state["turnId"] = result.get("turnId") if isinstance(result, dict) else None
    state["agentMessage"] = None
    state["status"] = "running"
    write_state(state_path, state)
    return state


def cancel(client: Any, state_path: Path) -> dict[str, Any]:
    state = read_state(state_path)
    if not state.get("taskId"):
        raise WorkflowError("task has no confirmed taskId")
    client.cancel(state["taskId"])
    return refresh(client, state_path)


def _finish_export(client: Any, state_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    spec = CollectionSpec.from_dict(state["spec"])
    download_pages(client, state_path, state)
    return export_rows(state_path, state, spec)


def _executions(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        items = result
    elif isinstance(result, dict):
        items = result.get("executions", result.get("items", []))
    else:
        raise WorkflowError("invalid executions response")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise WorkflowError("invalid executions list")
    return items


def _latest_message(result: Any) -> str | None:
    if isinstance(result, list):
        events = result
    elif isinstance(result, dict):
        events = result.get("events", result.get("items", []))
    else:
        return None
    if not isinstance(events, list):
        return None
    for event in reversed(events):
        if not isinstance(event, dict):
            continue
        if event.get("type") == "TurnStarted":
            break
        if event.get("type") == "MessageCompleted":
            payload = event.get("payload", event)
            if isinstance(payload, dict):
                for key in ("content", "text", "message"):
                    if isinstance(payload.get(key), str):
                        return payload[key]
    return None
