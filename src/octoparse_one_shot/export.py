"""Crash-safe page storage and deterministic dataset export."""

import csv
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .spec import CollectionSpec
from .state import read_state, write_state


class ExportError(RuntimeError):
    pass


def download_pages(client: Any, state_path: Path, state: dict[str, Any]) -> dict[str, Any]:
    pages_dir = state_path.with_name(state_path.name + ".pages")
    pages_dir.mkdir(parents=True, exist_ok=True)
    while not state.get("downloadComplete"):
        offset = int(state.get("nextOffset", 0))
        index = int(state.get("pageIndex", 0))
        payload = client.data(state["taskId"], state["lotNo"], offset)
        if not isinstance(payload, dict):
            raise ExportError("data page is not an object")
        rows = _rows(payload)
        rest = payload.get("restTotal")
        next_offset = payload.get("offset")
        if isinstance(rest, bool) or not isinstance(rest, int) or rest < 0:
            raise ExportError("data page has invalid restTotal")
        if isinstance(next_offset, bool) or not isinstance(next_offset, int):
            raise ExportError("data page has invalid offset")
        if rest > 0 and (not rows or next_offset == offset):
            raise ExportError("data pagination did not advance")
        page_path = pages_dir / f"{index:08d}.json"
        _atomic_text(page_path, json.dumps(rows, ensure_ascii=False) + "\n")
        state["pageIndex"] = index + 1
        state["nextOffset"] = next_offset
        state["downloadComplete"] = rest == 0
        write_state(state_path, state)
    return state


def export_rows(state_path: Path, state: dict[str, Any], spec: CollectionSpec) -> dict[str, Any]:
    kept, raw_count, unique_count = _cached_rows(state_path, state, spec)
    output = Path(state["outputPath"])
    jsonl_path = output if spec.output_format == "jsonl" else output.with_suffix(".jsonl")
    _write_rows(jsonl_path, kept, "jsonl", spec.fields)
    if spec.output_format == "csv":
        _write_rows(output, kept, "csv", spec.fields)
    missing_fields = _missing_fields(kept, spec.fields)
    state.update(
        status="complete" if len(kept) >= spec.target_count and not missing_fields else "partial",
        rawCount=raw_count,
        uniqueCount=unique_count,
        savedCount=len(kept),
        missingFields=missing_fields,
        outputPath=str(output),
        jsonlPath=str(jsonl_path),
    )
    write_state(state_path, state)
    return state


def export_cached(state_path: Path, output: Path, *, overwrite: bool = False) -> dict[str, Any]:
    """Export an existing run's complete page cache without API access or state changes."""
    state = read_state(state_path)
    if not state.get("downloadComplete"):
        raise ExportError("cached data is incomplete; resume the run before exporting")
    spec = CollectionSpec.from_dict(state["spec"])
    fmt = output.suffix.lower().lstrip(".")
    if fmt not in ("csv", "jsonl", "json"):
        raise ExportError("output filename must end in .csv, .jsonl, or .json")
    destination = output.resolve()
    pages_dir = state_path.with_name(state_path.name + ".pages").resolve()
    if destination == state_path.resolve() or destination.is_relative_to(pages_dir):
        raise ExportError("output must not replace the run state or cached pages")
    if destination.exists() and not overwrite:
        raise ExportError("output already exists; choose another path or pass --overwrite")
    kept, raw_count, unique_count = _cached_rows(state_path, state, spec)
    try:
        _write_rows(destination, kept, fmt, spec.fields)
    except OSError as exc:
        raise ExportError(f"cannot write output: {exc}") from exc
    missing_fields = _missing_fields(kept, spec.fields)
    return {
        "status": "exported",
        "collectionStatus": (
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
            key_fields = {key: row.get(key) for key in spec.dedupe_keys} if spec.dedupe_keys else {}
            if not any(value not in (None, "") for value in key_fields.values()):
                key_fields = row
            identity = json.dumps(key_fields, ensure_ascii=False, sort_keys=True, default=str)
            if identity not in seen:
                seen.add(identity)
                unique.append(row)
    return unique[: spec.target_count], raw_count, len(unique)


def _write_rows(
    output: Path, rows: list[dict[str, Any]], fmt: str, fields: tuple[str, ...]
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
                writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                for row in rows:
                    writer.writerow({field: _csv_cell(row.get(field)) for field in fields})
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, output)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)


def _missing_fields(rows: list[dict[str, Any]], fields: tuple[str, ...]) -> list[str]:
    return [
        field for field in fields
        if rows and not any(row.get(field) not in (None, "") for row in rows)
    ]


def _rows(payload: dict[str, Any]) -> list[dict[str, Any]]:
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
