"""The handoff contract between planning and collection."""

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any


class SpecError(ValueError):
    pass


@dataclass(frozen=True)
class CollectionSpec:
    source: str
    subject: str
    record_type: str
    target_count: int
    fields: tuple[str, ...]
    scope: str
    sort: str
    dedupe_keys: tuple[str, ...]
    output_format: str
    locale: str
    assumptions: tuple[str, ...]
    local_view_country: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "CollectionSpec":
        allowed = {
            "schemaVersion", "source", "subject", "recordType", "scope", "sort",
            "targetCount", "fields", "dedupeKeys", "outputFormat", "locale",
            "assumptions", "openQuestions", "localViewCountry",
        }
        if unknown := set(raw) - allowed:
            raise SpecError(f"unknown spec fields: {', '.join(sorted(unknown))}")
        if raw.get("schemaVersion") != 1:
            raise SpecError("schemaVersion must be 1")
        if raw.get("openQuestions"):
            raise SpecError("resolve openQuestions before collection")
        for key in ("source", "subject", "recordType", "scope", "sort"):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                raise SpecError(f"{key} must be a non-empty string")
        count = raw.get("targetCount")
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise SpecError("targetCount must be a positive integer")
        fields = _strings(raw.get("fields"), "fields", required=True)
        keys = _strings(raw.get("dedupeKeys", []), "dedupeKeys")
        fmt = raw.get("outputFormat", "jsonl")
        if fmt not in ("jsonl", "csv"):
            raise SpecError("outputFormat must be jsonl or csv")
        locale = raw.get("locale", "zh-CN")
        if not isinstance(locale, str) or not locale.strip():
            raise SpecError("locale must be a non-empty string")
        assumptions = _strings(raw.get("assumptions", []), "assumptions")
        market = raw.get("localViewCountry")
        if "localViewCountry" in raw and not (
            isinstance(market, str) and market.isascii() and market.isalpha() and len(market) == 2
        ):
            raise SpecError("localViewCountry must be a two-letter country code")
        return cls(
            source=raw["source"].strip(),
            subject=raw["subject"].strip(),
            record_type=raw["recordType"].strip(),
            target_count=count,
            fields=fields,
            scope=raw["scope"].strip(),
            sort=raw["sort"].strip(),
            dedupe_keys=keys,
            output_format=fmt,
            locale=locale.strip(),
            assumptions=assumptions,
            local_view_country=market.upper() if market else None,
        )

    def prompt(self) -> str:
        return "\n".join(
            (
                "Collect one dataset with these requirements:",
                f"Source: {self.source}",
                f"Subject: {self.subject}",
                f"Record type: {self.record_type}",
                f"Scope and exclusions: {self.scope}",
                f"Order: {self.sort}",
                f"Target: {self.target_count} distinct valid records",
                f"Fields: {', '.join(self.fields)}",
                f"Internal deduplication fields, if available: {', '.join(self.dedupe_keys) or 'none specified'}",
                "Keep source links where available. Do not invent missing values.",
                "Return the collected records as a dataset, not only a prose answer.",
            )
        )


def _strings(value: Any, name: str, *, required: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list) or (required and not value):
        raise SpecError(f"{name} must be a {'non-empty ' if required else ''}list")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise SpecError(f"{name} must contain non-empty strings")
    cleaned = tuple(item.strip() for item in value)
    if len(set(cleaned)) != len(cleaned):
        raise SpecError(f"{name} contains duplicates")
    return cleaned


def load_spec(path: Path) -> CollectionSpec:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SpecError(f"cannot read collection spec: {exc}") from exc
    if not isinstance(raw, dict):
        raise SpecError("collection spec must be a JSON object")
    return CollectionSpec.from_dict(raw)
