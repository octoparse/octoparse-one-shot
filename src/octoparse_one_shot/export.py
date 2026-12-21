"""Crash-safe page storage and deterministic dataset export."""

import csv
import json
import os
from pathlib import Path
import tempfile
from typing import Any

from .spec import CollectionSpec
from .state import write_state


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
    pages_dir = state_path.with_name(state_path.name + ".pages")
    unique: list[dict[str, Any]] = []
    seen: set[str] = set()
    raw_count = 0
    for page_path in sorted(pages_dir.glob("*.json")):
        page = json.loads(page_path.read_text(encoding="utf-8"))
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
    kept = unique[: spec.target_count]
    output = Path(state["outputPath"])
    output.parent.mkdir(parents=True, exist_ok=True)
    jsonl_path = output if spec.output_format == "jsonl" else output.with_suffix(".jsonl")
    _atomic_text(
        jsonl_path,
        "".join(json.dumps(row, ensure_ascii=False, default=str) + "\n" for row in kept),
    )
    if spec.output_format == "csv":
        fd, temp_name = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
                writer = csv.DictWriter(stream, fieldnames=spec.fields, extrasaction="ignore")
                writer.writeheader()
                for row in kept:
                    writer.writerow({field: _csv_cell(row.get(field)) for field in spec.fields})
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, output)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
    missing_fields = [
        field for field in spec.fields
        if kept and not any(row.get(field) not in (None, "") for row in kept)
    ]
    state.update(
        status="complete" if len(kept) >= spec.target_count and not missing_fields else "partial",
        rawCount=raw_count,
        uniqueCount=len(unique),
        savedCount=len(kept),
        missingFields=missing_fields,
        outputPath=str(output),
        jsonlPath=str(jsonl_path),
    )
    write_state(state_path, state)
    return state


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
