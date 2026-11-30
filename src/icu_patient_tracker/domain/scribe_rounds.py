"""Immutable scribe-rounds imports stored separately from the clinical chart."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from icu_patient_tracker.domain.enums import RoundShiftType


@dataclass(frozen=True, slots=True)
class ScribeRoundsEntry:
    import_id: UUID
    source_order: int
    service: str
    source_patient_name: str
    markdown_text: str
    plan_items: tuple[str, ...]
    matched_patient_id: UUID | None = None
    hospital_day_id: UUID | None = None
    task_ids: tuple[UUID, ...] = ()
    applied_at: datetime | None = None
    id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, slots=True)
class ScribeRoundsImport:
    source_hash: str
    source_title: str
    source_text: str
    rounds_date: date
    shift_type: RoundShiftType
    shift_id: UUID
    imported_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    id: UUID = field(default_factory=uuid4)
    entries: tuple[ScribeRoundsEntry, ...] = ()
