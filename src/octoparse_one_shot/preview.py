"""Small, provisional chat samples. Preview cursors never drive the final export."""

from collections.abc import Iterable
from hashlib import sha256
from http.client import HTTPException
import json
from pathlib import Path
from queue import Full, Queue
import re
from threading import Event
from typing import Any

from .client import ApiError, TransportError
from .export import ExportError, page_rows, row_identity, source_key
from .workflow import WorkflowError, execution_list


MAX_ROWS = 10
MAX_FIELDS = 5
MAX_CELL = 96
PRIVATE = re.compile(
    r"pass(?:word|wd|code)|secret|cookie|token|authorization|api[\s_-]*key|private[\s_-]*key|"
    r"credential|session[\s_-]*id|密码|密钥|口令|令牌|パスワード|비밀번호|contraseña|mot de passe|passwort",
    re.I,
)
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _cell(value: Any, secret: str) -> str:
    if value is None or isinstance(value, (dict, list)):
        return ""
    text = " ".join(CONTROL.sub(" ", str(value)).split())
    if (secret and secret in text) or re.search(r"(?i)op_sk_|bearer\s+|(?:token|api[_-]?key)=", text):
        return ""
    return text if len(text) <= MAX_CELL else text[:MAX_CELL - 1] + "…"


def _safe_field(name: str, secret: str) -> bool:
    return bool(name and not PRIVATE.search(name) and _cell(name, secret) == name)


def _requested_cells(row: dict, fields: list[str], secret: str) -> dict:
    cells = {}
    for field in fields:
        key = source_key(row, field)
        cells[field] = _cell(row[key], secret) if key and _safe_field(key, secret) else ""
    return cells


def _visible_cells(row: dict, secret: str, prefix: str = "", depth: int = 0) -> dict:
    """Use the returned keys, including short nested paths, for an explicit inspection."""
    cells = {}
    for name, value in row.items():
        key = prefix + name
        if not _safe_field(key, secret):
            continue
        if isinstance(value, dict) and depth < 2:
            cells.update(_visible_cells(value, secret, key + ".", depth + 1))
        else:
            if isinstance(value, list):
                value = ", ".join(filter(None, (_cell(v, secret) for v in value[:5])))
            if text := _cell(value, secret):
                cells[key] = text
    return cells


def view_data(client: Any, *, task_id: str | None = None, state: dict | None = None,
              lot_no: str | None = None, offset: int = 0, limit: int = 5) -> dict:
    """Read one bounded page, independent of the automatic preview and export cursors."""
    if not 1 <= limit <= MAX_ROWS or offset < 0:
        raise ValueError("view requires a limit of 1 to 10 and a nonnegative offset")
    if state is not None:
        task_id = state.get("taskId")
    if not task_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
        raise ValueError("a valid task ID is required")
    if lot_no is not None and not lot_no.strip():
        raise ValueError("lot number must not be empty")
    if state is not None and lot_no is None and state.get("exportScope") != "task":
        lot_no = state.get("lotNo")
        if not lot_no:
            executions = execution_list(client.executions(task_id))
            lot = executions[-1].get("dataLot") if executions else None
            if not isinstance(lot, dict) or not lot.get("lotNo"):
                return {"status": "no_data_yet", "taskId": task_id, "rows": [], "rowsRead": 0}
            lot_no = str(lot["lotNo"])

    page = client.data(task_id, lot_no, offset, size=limit)
    if not isinstance(page, dict):
        raise ExportError("data page is not an object")
    rows = page_rows(page)
    if len(rows) > limit or any(not isinstance(row, dict) for row in rows):
        raise ExportError("invalid view page")
    secret = getattr(client, "api_key", "")
    visible = [_visible_cells(row, secret) for row in rows]
    columns = dict.fromkeys(key for row in visible for key in row)
    # Prefer actual populated fields matching the request, then show other source
    # columns so mismatched labels do not turn a populated page into an empty table.
    requested = [source_key(columns, name) for name in state["spec"]["fields"]] if state else []
    fields = list(dict.fromkeys(key for key in [*requested, *columns] if key))
    shown = fields[:10]
    result = {"status": "viewed" if rows else "no_rows", "taskId": task_id,
              "lotNo": lot_no, "scope": "lot" if lot_no else "task", "rowsRead": len(rows),
              "fields": shown, "additionalFieldCount": len(fields) - len(shown),
              "rows": [{key: row.get(key, "") for key in shown} for row in visible] if shown else []}
    for source, target in (("total", "rawTotal"), ("restTotal", "restTotal"), ("offset", "nextOffset")):
        value = page.get(source)
        if type(value) is int and value >= 0:
            result[target] = value
    return result


def _sample(rows: Iterable[dict], spec: dict, checkpoint: dict, secret: str) -> list[dict]:
    seen = list(checkpoint.get("seen", []))[:MAX_ROWS]
    checkpoint["seen"] = seen
    if len(seen) == MAX_ROWS:
        return []
    fields = [name.strip() for name in spec["fields"] if _safe_field(name.strip(), secret)][:MAX_FIELDS]
    keys = tuple(key.strip() for key in spec.get("dedupeKeys", []))
    sample = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid preview row")
        identity = row_identity(row, keys).encode("utf-8")
        digest = sha256(identity).hexdigest()
        if digest in seen:
            continue
        cells = _requested_cells(row, fields, secret)
        if not any(cells.values()):
            continue
        seen.append(digest)
        sample.append(cells)
        if len(seen) == MAX_ROWS:
            break
    return sample


def _read(client: Any, task: str, spec: dict, previous: dict, stop: Event) -> tuple | None:
    items = execution_list(client.executions(task))
    if not items or stop.is_set():
        return None
    latest = items[-1]
    lot = latest.get("dataLot")
    if latest.get("result") not in (None, "Completed") or not isinstance(lot, dict):
        return None
    if not lot.get("lotNo") or lot.get("endedAt"):
        return None
    number = str(lot["lotNo"])
    # The position and raw count belong to the lot. The ten display slots belong to the task.
    checkpoint = previous.copy() if previous.get("lotNo") == number else {
        "lotNo": number, "seen": previous.get("seen", []),
    }
    offset = checkpoint.get("offset", 0)
    last_count = checkpoint.get("rawTotal", checkpoint.get("read", 0))
    full = len(checkpoint.get("seen", [])) >= MAX_ROWS
    if full and "rawTotal" in checkpoint:
        page = client.data(task, number, offset, size=1)
    else:
        page = client.data(task, number, offset)
    if not isinstance(page, dict):
        return None
    rows = page_rows(page)
    cursor = page.get("offset")
    if rows and (type(cursor) is not int or cursor <= offset
                 or any(not isinstance(row, dict) for row in rows)):
        return None
    if rows:
        checkpoint.update(offset=cursor, read=checkpoint.get("read", 0) + len(rows))
    read = checkpoint.get("read", 0)
    total = page.get("total")
    if type(total) is int and total >= max(read, last_count):
        checkpoint["rawTotal"] = total
    elif read > last_count:
        checkpoint.pop("rawTotal", None)
    count = checkpoint.get("rawTotal", read)
    if not rows and count <= last_count:
        return None
    sample = _sample(rows, spec, checkpoint, getattr(client, "api_key", ""))
    if not sample and count <= last_count:
        return checkpoint, None
    update = {"status": "preview", "source": "data", "rows": sample,
              "shownCount": len(checkpoint["seen"]), "rowsRead": read,
              "targetCount": spec["targetCount"]}
    if "rawTotal" in checkpoint:
        update["rawTotal"] = checkpoint["rawTotal"]
    return checkpoint, update


def watch(client: Any, state: dict, interval: float, stop: Event, queue: Queue) -> None:
    """Read at most one new page per poll. Only the foreground saves checkpoints."""
    previous = state.get("preview", {})
    while not stop.is_set():
        try:
            result = _read(client, state["taskId"], state["spec"], previous, stop)
            if result and not stop.is_set():
                checkpoint, update = result
                queue.put_nowait((checkpoint, update))
                previous = checkpoint
        except (ApiError, TransportError, OSError, HTTPException, ValueError,
                ExportError, WorkflowError, Full):
            pass  # Preview is optional. Keep the cursor and try again on the next poll.
        stop.wait(interval)


def final_sample(state: dict, secret: str) -> dict | None:
    """Handle fast tasks and rows that first became readable at export."""
    previous = state.get("preview", {})
    same_lot = previous.get("lotNo") == state["lotNo"]
    remaining = state["rawCount"] - (previous.get("read", 0) if same_lot else 0)
    if len(previous.get("seen", [])) >= MAX_ROWS or remaining <= 0 or not state["savedCount"]:
        return None
    checkpoint = previous.copy()
    try:
        with Path(state["jsonlPath"]).open(encoding="utf-8") as stream:
            sample = _sample((json.loads(line) for line in stream), state["spec"], checkpoint, secret)
    except (OSError, ValueError):
        return None
    if sample:
        return {"status": "preview", "source": "export", "rows": sample,
                "shownCount": len(checkpoint["seen"]),
                "savedCount": state["savedCount"], "targetCount": state["spec"]["targetCount"]}
    return None
