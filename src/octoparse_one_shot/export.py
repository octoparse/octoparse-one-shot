"""Crash-safe page storage and deterministic dataset export."""

import csv
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from .client import ApiError, TransportError
from .spec import CollectionSpec
from .state import read_state, write_state


class ExportError(RuntimeError):
    pass


def _column(name: str) -> str:
    return re.sub(r"[\s_-]+", "", name.casefold())


# Directional aliases. A generic email is not proof of a public contact address.
_ALIASES = {
    _column(label): {_column(name) for name in sources}
    for labels, sources in (
        (("name", "company", "公司名", "公司名称", "企业名称", "名称"), ("company_name", "business_name")),
        (("地址", "公司地址"), ("address", "company_address")),
        (("官网", "官方网站", "公司官网", "website", "website_url"),
         ("official_website", "company_website", "website")),
        (("邮箱", "电子邮箱", "联系邮箱", "email", "email_address", "contact_email"),
         ("public_contact_email", "public_email", "contact_email", "email")),
        (("公开联系邮箱", "公开邮箱"), ("public_contact_email",)),
        (("地图链接", "谷歌地图链接", "google_maps_url", "maps_url"), ("google_maps_listing_url",)),
    )
    for label in labels
}


def source_key(row: dict, field: str) -> str | None:
    """Prefer actual column names and never pick arbitrarily between candidates."""
    if field in row:
        return field
    token = _column(field)
    matching = [name for name in row if _column(name) == token]
    if not matching and token in _ALIASES:
        matching = [name for name in row if _column(name) in _ALIASES[token]]
    return matching[0] if len(matching) == 1 else None


def _read_page(client: Any, task: str, lot: str | None, offset: int) -> tuple[list[dict], int, int]:
    payload = client.data(task, lot, offset)
    if not isinstance(payload, dict):
        raise ExportError("data page is not an object")
    rows = page_rows(payload)
    if any(not isinstance(row, dict) for row in rows):
        raise ExportError("data row is not an object")
    rest, cursor = payload.get("restTotal"), payload.get("offset")
    if type(rest) is not int or rest < 0:
        raise ExportError("data page has invalid restTotal")
    if type(cursor) is not int:
        raise ExportError("data page has invalid offset")
    if rest and (not rows or cursor <= offset):
        raise ExportError("data pagination did not advance")
    return rows, cursor, rest


def download_pages(client: Any, state_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    pages_dir = state_path.with_name(state_path.name + ".pages")
    pages_dir.mkdir(parents=True, exist_ok=True)
    while not state.get("downloadComplete"):
        offset = int(state.get("nextOffset", 0))
        index = int(state.get("pageIndex", 0))
        rows, next_offset, rest = _read_page(client, state["taskId"], state["lotNo"], offset)
        page_path = pages_dir / f"{index:08d}.json"
        _atomic_text(page_path, json.dumps(rows, ensure_ascii=False) + "\n")
        state["pageIndex"] = index + 1
        state["nextOffset"] = next_offset
        state["downloadComplete"] = rest == 0
        if not index and not rows and state["lotNo"]:
            state["emptyLot"] = True
        write_state(state_path, state)
    return state


def export_rows(state_path: Path, state: dict[str, Any], spec: CollectionSpec) -> dict[str, Any]:
    kept, raw_count, unique_count = _cached_rows(state_path, state, spec)
    recovery = state.get("exportScope") == "task"
    if not raw_count and recovery:
        state.update(rawCount=0, uniqueCount=0, savedCount=0, exportStatus="empty")
        write_state(state_path, state)
        return state
    output = Path(state["outputPath"])
    jsonl_path = output if spec.output_format == "jsonl" else output.with_suffix(".jsonl")
    _write_rows(jsonl_path, kept, "jsonl", spec.fields)
    if spec.output_format == "csv":
        _write_rows(output, kept, "csv", spec.fields)
    missing_fields = _missing_fields(kept, spec.fields)
    if state["downloadComplete"]:
        if recovery:
            state["exportStatus"] = "exported"
            if state["status"] == "empty":
                state["status"] = "partial"
        else:
            state["status"] = "complete" if len(kept) >= spec.target_count and not missing_fields else "partial"
            state.pop("exportStatus", None)
    state.update(
        rawCount=raw_count,
        uniqueCount=unique_count,
        savedCount=len(kept),
        missingFields=missing_fields,
        outputPath=str(output),
        jsonlPath=str(jsonl_path),
    )
    write_state(state_path, state)
    return state


def _destination(output: Path, overwrite: bool) -> tuple[Path, str]:
    fmt = output.suffix.lower().lstrip(".")
    if fmt not in ("csv", "jsonl", "json"):
        raise ExportError("output filename must end in .csv, .jsonl, or .json")
    destination = output.resolve()
    if destination.exists() and not overwrite:
        raise ExportError("output already exists; choose another path or pass --overwrite")
    return destination, fmt


def export_task(client: Any, task: str, output: Path, *, overwrite: bool = False) -> dict[str, Any]:
    """Read a task-wide snapshot without requiring a spec or changing any run."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task):
        raise ExportError("a valid task ID is required")
    destination, fmt = _destination(output, overwrite)
    rows: list[dict] = []
    offset = 0
    summary = {"taskId": task, "exportScope": "task", "format": fmt}
    while True:
        try:
            page, offset, rest = _read_page(client, task, None, offset)
        except (ApiError, TransportError, ExportError, TimeoutError):
            if not rows:
                raise
            summary["exportStatus"] = "interrupted"
            break
        rows.extend(page)
        if not rest:
            break
    if not rows:
        return dict(summary, status="empty", savedCount=0, rawCount=0, outputPath=None)
    fields = tuple(dict.fromkeys(key for row in rows for key in row))
    _write_rows(destination, rows, fmt, fields, exact=True)
    return dict(summary, status="exported", rawCount=len(rows), savedCount=len(rows),
                outputPath=str(destination))


def export_cached(state_path: Path, output: Path, *, overwrite: bool = False) -> dict[str, Any]:
    """Export an existing run's complete page cache without API access or state changes."""
    state = read_state(state_path)
    if not state.get("downloadComplete"):
        raise ExportError("cached data is incomplete; resume the run before exporting")
    spec = CollectionSpec.from_dict(state["spec"])
    destination, fmt = _destination(output, overwrite)
    pages_dir = state_path.with_name(state_path.name + ".pages").resolve()
    if destination == state_path.resolve() or destination.is_relative_to(pages_dir):
        raise ExportError("output must not replace the run state or cached pages")
    kept, raw_count, unique_count = _cached_rows(state_path, state, spec)
    try:
        _write_rows(destination, kept, fmt, spec.fields)
    except OSError as exc:
        raise ExportError(f"cannot write output: {exc}") from exc
    missing_fields = _missing_fields(kept, spec.fields)
    return {
        "status": "exported",
        "collectionStatus": state["status"] if state.get("exportScope") == "task" else (
            "complete" if len(kept) >= spec.target_count and not missing_fields else "partial"
        ),
        "taskId": state.get("taskId"),
        "targetCount": spec.target_count,
        "rawCount": raw_count,
        "uniqueCount": unique_count,
        "savedCount": len(kept),
        "missingFields": missing_fields,
        "format": fmt,
        "outputPath": str(destination),
    }


def _cached_rows(
    state_path: Path, state: dict[str, Any], spec: CollectionSpec
) -> tuple[list[dict[str, Any]], int, int]:
    pages_dir = state_path.with_name(state_path.name + ".pages")
    page_count = state.get("pageIndex")
    if isinstance(page_count, bool) or not isinstance(page_count, int) or page_count < 1:
        raise ExportError("run has no cached data pages")
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    raw_count = 0
    for index in range(page_count):
        page_path = pages_dir / f"{index:08d}.json"
        try:
            page = json.loads(page_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ExportError(f"cannot read cached page: {page_path}") from exc
        if not isinstance(page, list):
            raise ExportError(f"invalid page file: {page_path}")
        for row in page:
            raw_count += 1
            if not isinstance(row, dict):
                raise ExportError("data row is not an object")
            identity = row_identity(row, spec.dedupe_keys)
            if identity not in seen:
                seen.add(identity)
                unique.append(row)
    return unique[: spec.target_count], raw_count, len(unique)


def _write_rows(
    output: Path, rows: list[dict[str, Any]], fmt: str, fields: tuple[str, ...], *, exact: bool = False
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "jsonl":
        _atomic_text(
            output,
            "".join(json.dumps(row, ensure_ascii=False, default=str) + "\n" for row in rows),
        )
    elif fmt == "json":
        _atomic_text(output, json.dumps(rows, ensure_ascii=False, indent=2, default=str) + "\n")
    elif fmt == "csv":
        fd, temp_name = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.writer(stream)
                writer.writerow([_csv_cell(field) for field in fields])
                for row in rows:
                    writer.writerow([_csv_cell(row.get(field if exact else source_key(row, field)))
                                     for field in fields])
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, output)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)


def _missing_fields(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> list[str]:
    return [
        field for field in fields
        if rows and not any(row.get(source_key(row, field)) not in (None, "") for row in rows)
    ]


def row_identity(row: dict[str, Any], keys: tuple[str, ...]) -> str:
    fields = {key: row.get(key) for key in keys}
    if not any(value not in (None, "") for value in fields.values()):
        fields = row
    return json.dumps(fields, ensure_ascii=False, sort_keys=True, default=str)


def page_rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
    for key in ("data", "dataList", "items"):
        if key in payload:
            rows = payload[key]
            if isinstance(rows, list):
                return rows
            raise ExportError(f"data page field {key} is not a list")
    raise ExportError("data page has no rows field")


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    result = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    if result.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + result
    return result


def _atomic_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        if os.path.exists(temp_name):
            os.unlink(temp_name)
