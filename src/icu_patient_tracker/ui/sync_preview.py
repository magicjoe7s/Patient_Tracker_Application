"""Readable patient snapshots for side-by-side conflict review."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class _SnapshotValue:
    value: str
    location: str
    field: str
    edited_at: datetime | None


def _label(name: str) -> str:
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", name.lstrip("_"))
    return words.replace("_", " ").strip().capitalize()


def _typed_value(value: object) -> object:
    if isinstance(value, dict) and "value" in value and "fields" not in value:
        return value["value"]
    return value


def _timestamp(value: object) -> datetime | None:
    raw = _typed_value(value)
    if not isinstance(raw, str):
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _display(value: object) -> str:
    raw = _typed_value(value)
    if raw is None:
        return "Not set"
    if isinstance(raw, bool):
        return "Yes" if raw else "No"
    return str(raw)


def _item_label(value: object, index: int) -> str:
    if not isinstance(value, dict):
        return f"Item {index}"
    kind = _label(str(value.get("type", "item")))
    fields = value.get("fields")
    if not isinstance(fields, dict):
        return f"{kind} {index}"
    for key in ("day_number", "calendar_date", "label", "title", "name", "segment"):
        if key in fields:
            detail = _display(fields[key])
            if detail != "Not set":
                return f"{kind} {detail}"
    return f"{kind} {index}"


def _flatten_snapshot(payload: dict[str, object]) -> dict[tuple[str, ...], _SnapshotValue]:
    flattened: dict[tuple[str, ...], _SnapshotValue] = {}

    def visit(
        value: object,
        key_path: tuple[str, ...],
        display_path: tuple[str, ...],
        edited_at: datetime | None,
    ) -> None:
        if isinstance(value, dict) and "fields" in value:
            fields = value.get("fields")
            if not isinstance(fields, dict):
                return
            current_edit = _timestamp(fields.get("updated_at")) or edited_at
            for name, child in fields.items():
                if name in {"id", "created_at", "updated_at"} or name.endswith("_id"):
                    continue
                visit(
                    child,
                    (*key_path, name),
                    (*display_path, _label(name)),
                    current_edit,
                )
            return
        if isinstance(value, dict) and value.get("type") == "tuple":
            visit(value.get("value", []), key_path, display_path, edited_at)
            return
        if isinstance(value, list):
            if not value:
                flattened[key_path] = _SnapshotValue(
                    "None",
                    " > ".join(display_path[:-1]) or "Patient record",
                    display_path[-1] if display_path else "Patient",
                    edited_at,
                )
                return
            for index, child in enumerate(value, 1):
                visit(
                    child,
                    (*key_path, str(index)),
                    (*display_path, _item_label(child, index)),
                    edited_at,
                )
            return
        location = " > ".join(display_path[:-1]) or "Patient record"
        field = display_path[-1] if display_path else "Patient"
        flattened[key_path] = _SnapshotValue(_display(value), location, field, edited_at)

    patient = payload.get("patient")
    if patient is None:
        flattened[("patient",)] = _SnapshotValue(
            "Patient deleted", "Patient record", "Patient", None
        )
    else:
        visit(patient, (), ("Patient record",), None)
    return flattened


def patient_name(payload: dict[str, object]) -> str:
    patient = payload.get("patient")
    if not isinstance(patient, dict):
        return "Deleted patient"
    fields = patient.get("fields")
    if not isinstance(fields, dict):
        return "Unknown patient"
    name = _display(fields.get("name"))
    return name if name != "Not set" else "Unnamed patient"


def latest_edit(payload: dict[str, object]) -> datetime | None:
    """Return the newest recorded edit anywhere in a patient snapshot."""
    timestamps: list[datetime] = []

    def visit(value: object) -> None:
        if isinstance(value, dict):
            fields = value.get("fields")
            if isinstance(fields, dict):
                parsed = _timestamp(fields.get("updated_at"))
                if parsed is not None:
                    timestamps.append(parsed)
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(payload.get("patient"))
    return max(timestamps) if timestamps else None


def recommended_source(
    local: dict[str, object], server: dict[str, object]
) -> Literal["local", "server"] | None:
    """Suggest the complete snapshot containing the most recent recorded edit."""
    local_edit = latest_edit(local)
    server_edit = latest_edit(server)
    if local_edit is None or server_edit is None or local_edit == server_edit:
        return None
    return "local" if local_edit > server_edit else "server"


def _format_time(value: datetime | None) -> str:
    if value is None:
        return "time unavailable"
    return value.astimezone(UTC).strftime("%b %d, %Y at %I:%M %p UTC").replace(" 0", " ")


def describe_snapshot(payload: dict[str, object]) -> str:
    if payload.get("patient") is None:
        return "Patient deleted"
    lines: list[str] = []

    def render(value: Any, label: str, depth: int = 0) -> None:
        prefix = "  " * depth
        if isinstance(value, dict):
            if value.get("type") == "UUID":
                return
            if "fields" in value:
                lines.append(f"{prefix}{label}")
                for name, field in value["fields"].items():
                    if name in {"id", "created_at", "updated_at"} or name.endswith("_id"):
                        continue
                    render(field, _label(name), depth + 1)
            elif "value" in value:
                render(value["value"], label, depth)
        elif isinstance(value, list):
            lines.append(f"{prefix}{label}:" + (" None" if not value else ""))
            for index, item in enumerate(value, 1):
                render(item, _item_label(item, index), depth + 1)
        else:
            lines.append(f"{prefix}{label}: {_display(value)}")

    render(payload["patient"], "Patient")
    return "\n".join(lines)


def compare_snapshots(local: dict[str, object], server: dict[str, object]) -> str:
    """Identify each discrepancy with its patient, location, and two values."""
    local_values = _flatten_snapshot(local)
    server_values = _flatten_snapshot(server)
    local_name = patient_name(local)
    server_name = patient_name(server)
    patient = local_name if local_name == server_name else f"{local_name} / {server_name}"
    sections = [f"PATIENT: {patient}"]
    count = 0

    for key in sorted(set(local_values) | set(server_values)):
        left = local_values.get(key)
        right = server_values.get(key)
        left_value = left.value if left is not None else "Not present"
        right_value = right.value if right is not None else "Not present"
        if left_value == right_value:
            continue
        count += 1
        example = left or right
        assert example is not None
        lines = [
            f"DISCREPANCY {count}",
            f"Location: {example.location}",
            f"Field: {example.field}",
            f"This computer: {left_value}",
            f"Other computer / server: {right_value}",
        ]
        left_time = left.edited_at if left is not None else None
        right_time = right.edited_at if right is not None else None
        if left_time is not None and right_time is not None and left_time != right_time:
            newer = "This computer" if left_time > right_time else "Other computer / server"
            newest = max(left_time, right_time)
            lines.append(f"Suggested for this discrepancy: {newer} ({_format_time(newest)})")
        sections.append("\n".join(lines))

    if count == 0:
        sections.append("No visible field discrepancies")
    recommendation = recommended_source(local, server)
    if recommendation == "local":
        sections.insert(
            1,
            "SUGGESTED COMPLETE VERSION: Keep this computer\n"
            f"Latest recorded edit: {_format_time(latest_edit(local))}",
        )
    elif recommendation == "server":
        sections.insert(
            1,
            "SUGGESTED COMPLETE VERSION: Use other computer / server\n"
            f"Latest recorded edit: {_format_time(latest_edit(server))}",
        )
    else:
        sections.insert(1, "SUGGESTED COMPLETE VERSION: None — review the values manually")
    return "\n\n".join(sections)
