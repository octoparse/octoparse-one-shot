"""Dataset task lifecycle. Network calls are injected for offline testing."""

import json
from pathlib import Path
from typing import Any

from .advice import access_reason
from .client import ApiError, TransportError
from .events import history, latest_message
from .export import ExportError, download_pages, export_rows
from .spec import CollectionSpec, load_spec
from .state import read_state, state_lock, write_state
from .turns import choose_country, reconcile, send_reply as send_reply


class WorkflowError(RuntimeError):
    pass


def start(client: Any, spec_path: Path, state_path: Path, output_path: Path, *,
          country: str | None = None, confirm_proxy_fees: str | None = None,
          skip_advice: bool = False) -> dict[str, Any]:
    spec = load_spec(spec_path)
    if state_path.exists():
        raise WorkflowError("state file already exists; use resume instead of creating another task")
    title = " ".join(f"{spec.subject} - {spec.record_type}".split())[:256].rstrip()
    prompt = spec.prompt()
    if len(prompt) > 100_000:
        raise WorkflowError("collection prompt exceeds the Octoparse limit of 100000 characters")
    selected = choose_country(client, country, confirm_proxy_fees)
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
    if selected:
        state["proxyCountry"] = selected
    if skip_advice:
        state["proxyAdviceHandled"] = True
    with state_lock(state_path):
        if state_path.exists():
            raise WorkflowError("state file already exists; use resume instead of creating another task")
        write_state(state_path, state)
    try:
        response = client.create_dataset(title=title, prompt=prompt,
                                         **({"country": selected} if selected else {}))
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
    with state_lock(state_path):
        return _refresh(client, state_path)


def _refresh(client: Any, state_path: Path) -> dict[str, Any]:
    state = read_state(state_path)
    if not state.get("taskId"):
        raise WorkflowError("creation outcome is unknown; inspect Octoparse before retrying")
    if state["status"] in ("complete", "partial"):
        return state
    if state["status"] in ("failed", "cancelled", "empty"):
        return _recover(client, state_path, state)
    if state.get("lotNo"):
        return _finish_export(client, state_path, state)
    result = client.status(state["taskId"])
    if not isinstance(result, dict):
        raise WorkflowError("status response is not an object")
    stage = result.get("stage")
    state["agentStage"] = stage
    if stage in ("Failed", "Cancelled"):
        state.pop("pendingTurn", None)
        state["status"] = "failed" if stage == "Failed" else "cancelled"
        state["failureKind"] = result.get("failureKind")
        state.pop("siteAccessReason", None)
        if stage == "Failed" and (reason := access_reason(result.get("failureMessage"))):
            state["siteAccessReason"] = reason
        return _recover(client, state_path, state)
    if not reconcile(client, state, result):
        write_state(state_path, state)
        return state
    if stage == "Answered":
        state["status"] = "waiting_for_user"
        state["agentMessage"] = latest_message(history(client, state["taskId"]))
        write_state(state_path, state)
        return state
    if stage != "Completed":
        state["status"] = "running"
        write_state(state_path, state)
        return state
    executions = client.executions(state["taskId"])
    items = execution_list(executions)
    if not items:
        state["status"] = "waiting_for_data_lot"
        write_state(state_path, state)
        return state
    latest = items[-1]
    lot = latest.get("dataLot")
    if not lot:
        state["status"] = "empty"
        return _recover(client, state_path, state)
    if not isinstance(lot, dict):
        raise WorkflowError("invalid dataLot in execution")
    if not lot.get("endedAt"):
        state["status"] = "waiting_for_data_lot"
        write_state(state_path, state)
        return state
    if not lot.get("lotNo"):
        state["status"] = "empty"
        return _recover(client, state_path, state)
    state["lotNo"] = str(lot["lotNo"])
    state["status"] = "exporting"
    write_state(state_path, state)
    return _finish_export(client, state_path, state)


def cancel(client: Any, state_path: Path) -> dict[str, Any]:
    with state_lock(state_path):
        state = read_state(state_path)
        if not state.get("taskId"):
            raise WorkflowError("task has no confirmed taskId")
        client.cancel(state["taskId"])
        return _refresh(client, state_path)


def _recover(client: Any, state_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    """An unsuccessful end can leave rows even without a finalized data lot."""
    if state.get("exportStatus") == "exported":
        return state
    if not state.get("outputPath"):
        write_state(state_path, state)
        return state
    if state.get("exportScope") != "task" or state.get("exportStatus") == "empty":
        # A lot-specific cursor cannot be used for a task-wide read.
        state.update(exportScope="task", lotNo=None, pageIndex=0, nextOffset=0,
                     downloadComplete=False)
        state.pop("exportStatus", None)
        write_state(state_path, state)
    return _finish_export(client, state_path, state)


def _finish_export(client: Any, state_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    spec = CollectionSpec.from_dict(state["spec"])
    try:
        download_pages(client, state_path, state)
    except (ApiError, TransportError, ExportError, TimeoutError) as exc:
        state["exportStatus"] = "interrupted" if state.get("pageIndex") else "unavailable"
        state["exportError"] = exc.code if isinstance(exc, ApiError) else type(exc).__name__
        write_state(state_path, state)
        if state.get("pageIndex"):
            export_rows(state_path, state, spec)
        if state.get("exportScope") == "task":
            return state
        raise
    state.pop("exportError", None)
    if state.pop("emptyLot", False):
        # A closed, empty final lot can follow an earlier execution with data.
        state["status"] = "empty"
        return _recover(client, state_path, state)
    return export_rows(state_path, state, spec)


def execution_list(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        items = result
    elif isinstance(result, dict):
        items = result.get("executions", result.get("items", []))
    else:
        raise WorkflowError("invalid executions response")
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise WorkflowError("invalid executions list")
    return items
