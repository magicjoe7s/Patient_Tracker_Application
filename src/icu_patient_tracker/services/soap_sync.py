"""Section-aware two-way SOAP sync: what changed, what it did, and how to undo it.

Two rules make reverse-mapping from a note into the chart safer:

1. **Only sections the clinician actually edited are applied.** Every autosave used to
   re-apply every recognised section, so an untouched-but-stale problem list or code
   status in the note could overwrite newer edits made in the structured panels. A
   section is now applied only if its parsed value differs from the previously stored
   note.
2. **Structural changes are reported and can be undone.** Free-text sections (exam,
   treatment, assessment, one-liner, staff) mirror silently. Changes to problems,
   devices, diagnostics, code status, and acuity produce a receipt listing exactly what
   changed, which the UI shows with an Undo button. Undo restores only those structural
   parts, so text typed since is never lost, and it is refused if anything structural
   changed after the sync.
"""

from __future__ import annotations

import pickle
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

from icu_patient_tracker.domain.enums import ProblemStatus, TaskCategory, TaskStatus
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.problem import Problem
from icu_patient_tracker.persistence.clinical_payload import dump_payload, encode_value
from icu_patient_tracker.services.er_document_mapping import ParsedERDocument
from icu_patient_tracker.services.soap_mapping import ParsedSOAP
from icu_patient_tracker.utils.identity_matching import match_lines

# ParsedSOAP fields that must change together (one heading each in the note).
_GROUPS: tuple[tuple[str, ...], ...] = (
    ("diagnostic_summary", "diagnostic_entries", "diagnostic_plain_entries"),
    ("overnight_resident", "faculty"),
)
# Groups that change chart structure (reported, undoable) rather than free text.
STRUCTURAL_GROUPS = frozenset(
    {
        "code_status",
        "clinical_trend",
        "problems",
        "instrumentation",
        "diagnostic_summary",
    }
)
# Note sections to re-render from the chart when a structural group is undone.
REFRESH_SECTION_FOR_GROUP = {
    "code_status": "meta",
    "clinical_trend": "meta",
    "problems": "problem_list",
    "instrumentation": "instrumentation",
    "diagnostic_summary": "diagnostics",
}
ER_REFRESH_SECTION_FOR_GROUP = {"problems": "problems", "diagnostics": "diagnostics"}
# Consecutive syncs of one note within this window merge into one undoable receipt.
COALESCE_SECONDS = 180.0


def _soap_groups() -> tuple[tuple[str, ...], ...]:
    grouped = {name for group in _GROUPS for name in group}
    singles = tuple((item.name,) for item in fields(ParsedSOAP) if item.name not in grouped)
    return (*singles, *_GROUPS)


def _empty(name: str) -> object:
    return () if name == "diagnostic_plain_entries" else None


def changed_sections(new: ParsedSOAP, old: ParsedSOAP | None) -> ParsedSOAP:
    """Keep only sections whose parsed content differs from the previous note."""
    if old is None:
        return new
    cleared: dict[str, object] = {}
    for group in _soap_groups():
        if all(getattr(new, name) == getattr(old, name) for name in group):
            cleared.update({name: _empty(name) for name in group})
    return replace(new, **cleared)  # type: ignore[arg-type]


def split_structural(parsed: ParsedSOAP) -> tuple[ParsedSOAP, ParsedSOAP]:
    """Return (free-text-only, structural-only) views of one parsed note."""
    clear_for_text_only: dict[str, object] = {}
    clear_for_structural_only: dict[str, object] = {}
    for group in _soap_groups():
        target = (
            clear_for_text_only if group[0] in STRUCTURAL_GROUPS else clear_for_structural_only
        )
        target.update({name: _empty(name) for name in group})
    return (
        replace(parsed, **clear_for_text_only),  # type: ignore[arg-type]
        replace(parsed, **clear_for_structural_only),  # type: ignore[arg-type]
    )


def applied_groups(parsed: ParsedSOAP) -> frozenset[str]:
    # None means "section not present"; an empty tuple is a real (emptied) section,
    # except for diagnostic_plain_entries whose absent value is ().
    return frozenset(
        group[0]
        for group in _soap_groups()
        if any(getattr(parsed, name) != _empty(name) for name in group)
    )


def changed_er_sections(
    new: ParsedERDocument, old: ParsedERDocument | None
) -> ParsedERDocument:
    if old is None:
        return new
    return ParsedERDocument(
        problems=None if new.problems == old.problems else new.problems,
        diagnostics=None if new.diagnostics == old.diagnostics else new.diagnostics,
    )


def applied_er_groups(parsed: ParsedERDocument) -> frozenset[str]:
    return frozenset(
        name
        for name, value in (("problems", parsed.problems), ("diagnostics", parsed.diagnostics))
        if value is not None
    )


def _days_from(patient: Patient, day_id: UUID) -> tuple[HospitalDay, ...]:
    target = next((day for day in patient.hospital_days if day.id == day_id), None)
    if target is None:
        return ()
    return tuple(day for day in patient.hospital_days if day.day_number >= target.day_number)


def _strip(value: object) -> object:
    if isinstance(value, dict):
        return {key: _strip(item) for key, item in value.items() if key != "updated_at"}
    if isinstance(value, list):
        return [_strip(item) for item in value]
    return value


def structural_fingerprint(patient: Patient, day_id: UUID) -> str:
    """Fingerprint exactly the chart parts a SOAP sync may change (and Undo restores)."""
    days = [
        {
            "id": str(day.id),
            "acuity": day.acuity.value,
            "problems": encode_value(day.problem_list),
            "devices": encode_value(day.instrumentation),
            "tasks": [encode_value(task) for task in day.tasks],
        }
        for day in _days_from(patient, day_id)
    ]
    payload = {
        "code_status": patient.code_status.value,
        "acuity": patient.acuity.value,
        "days": days,
    }
    return dump_payload(_strip(payload))  # type: ignore[arg-type]


def describe_changes(before: Patient, after: Patient, day_id: UUID) -> tuple[str, ...]:
    """Human-readable list of structural chart changes on the synced day."""
    changes: list[str] = []
    if before.code_status is not after.code_status:
        changes.append(f"Code status {before.code_status.value} → {after.code_status.value}")
    old_day = next((day for day in before.hospital_days if day.id == day_id), None)
    new_day = next((day for day in after.hospital_days if day.id == day_id), None)
    if old_day is None or new_day is None:
        return tuple(changes)
    if old_day.acuity is not new_day.acuity:
        changes.append(f"Acuity {old_day.acuity.value} → {new_day.acuity.value}")

    old_problems = {p.lineage_id: p for p in old_day.problem_list.active_problems}
    new_problems = {p.lineage_id: p for p in new_day.problem_list.active_problems}
    old_all = {p.lineage_id: p for p in old_day.problem_list.problems}
    new_all = {p.lineage_id: p for p in new_day.problem_list.problems}
    for lineage, problem in new_problems.items():
        previous = old_problems.get(lineage)
        if previous is None:
            verb = "Reactivated" if lineage in old_all else "Added"
            changes.append(f"{verb} problem: {problem.title}")
        elif previous.title != problem.title:
            changes.append(f"Problem renamed: {previous.title} → {problem.title}")
    for lineage, problem in old_problems.items():
        if lineage in new_problems:
            continue
        verb = "Resolved" if lineage in new_all else "Removed"
        changes.append(f"{verb} problem: {problem.title}")

    old_devices = {d.id: d for d in old_day.instrumentation.active_devices}
    new_devices = {d.id: d for d in new_day.instrumentation.active_devices}
    for identity, device in new_devices.items():
        previous_device = old_devices.get(identity)
        if previous_device is None:
            changes.append(f"Added device: {device.anatomical_location}")
        elif previous_device.anatomical_location != device.anatomical_location:
            changes.append(
                f"Device changed: {previous_device.anatomical_location} → "
                f"{device.anatomical_location}"
            )
    changes.extend(
        f"Removed device: {device.anatomical_location}"
        for identity, device in old_devices.items()
        if identity not in new_devices
    )

    def diagnostics(day: HospitalDay) -> dict[UUID, object]:
        return {
            task.lineage_id: task
            for task in day.tasks
            if task.category is TaskCategory.DIAGNOSTIC
            and task.status is not TaskStatus.CANCELLED
        }

    old_dx = diagnostics(old_day)
    new_dx = diagnostics(new_day)
    for lineage, task in new_dx.items():
        previous_task = old_dx.get(lineage)
        title = getattr(task, "title", "")
        if previous_task is None:
            changes.append(f"Added diagnostic: {title}")
            continue
        if getattr(previous_task, "status", None) != getattr(task, "status", None):
            state = "done" if getattr(task, "status", None) is TaskStatus.COMPLETED else "reopened"
            changes.append(f"Diagnostic {state}: {title}")
        old_result = getattr(getattr(previous_task, "diagnostic_result", None), "result_text", "")
        new_result = getattr(getattr(task, "diagnostic_result", None), "result_text", "")
        if old_result != new_result:
            changes.append(f"Diagnostic result: {title}")
    changes.extend(
        f"Removed diagnostic: {getattr(task, 'title', '')}"
        for lineage, task in old_dx.items()
        if lineage not in new_dx
    )
    return tuple(changes)


# A problem removed from a note is resolved (kept in history) when it has any history;
# a line typed and deleted again within a few hours is simply removed.
FRESH_PROBLEM_HOURS = 6


def has_clinical_history(problem: Problem, now: datetime | None = None) -> bool:
    if problem.source_problem_id is not None or problem.occurrence_number > 1:
        return True
    if any(value.strip() for value in (problem.assessment, problem.plan, problem.notes)):
        return True
    age = (now or datetime.now(UTC)) - problem.identified_at
    return age.total_seconds() > FRESH_PROBLEM_HOURS * 3600


def retire_problem_lineage(patient: Patient, day: HospitalDay, problem: Problem) -> None:
    """Resolve a problem removed from the note on this and later days, keeping history.

    Brand-new problems with no history (typed and deleted again) are removed instead,
    so a typo never leaves a misleading "resolved" problem behind.
    """
    keep_history = has_clinical_history(problem)
    for candidate_day in _days_from(patient, day.id):
        for occurrence in tuple(candidate_day.problem_list.problems):
            if occurrence.lineage_id != problem.lineage_id:
                continue
            if not keep_history:
                candidate_day.problem_list.remove(occurrence.id)
            elif occurrence.status not in {ProblemStatus.RESOLVED, ProblemStatus.INACTIVE}:
                occurrence.resolve()


def reactivate_problem(
    patient: Patient, day: HospitalDay, title: str
) -> Problem | None:
    """Bring back a resolved problem when its title is typed into the note again."""
    wanted = _normalize_title(title)
    match = next(
        (
            problem
            for problem in day.problem_list.problems
            if problem.status in {ProblemStatus.RESOLVED, ProblemStatus.INACTIVE}
            and _normalize_title(problem.title) == wanted
        ),
        None,
    )
    if match is None:
        return None
    for candidate_day in _days_from(patient, day.id):
        for occurrence in candidate_day.problem_list.problems:
            if occurrence.lineage_id == match.lineage_id and occurrence.status in {
                ProblemStatus.RESOLVED,
                ProblemStatus.INACTIVE,
            }:
                occurrence.change_status(ProblemStatus.ACTIVE)
    return match


def _normalize_title(value: str) -> str:
    return " ".join(value.casefold().split())


def merge_list_section[T](
    note: Sequence[T],
    base: Sequence[T] | None,
    chart: Sequence[T],
    key: Callable[[T], str],
) -> tuple[tuple[T, ...], tuple[str, ...], tuple[str, ...]]:
    """Three-way merge of one list section (problems or devices).

    ``base`` is the note as last saved, ``note`` is what was just typed, and ``chart``
    is what the structured panels hold now. Changes made outside the note since the
    last save survive instead of being overwritten by a stale copy in the note:

    * items added in the chart (not in base, not in the note) are kept;
    * items removed in the chart that the note still lists unchanged stay removed.

    Base and chart items are paired by similarity, so formatting differences (for
    example a device line gaining "placed 11-14") are not mistaken for add + remove.
    Returns (merged items, titles kept from the chart, titles kept removed).
    """
    if base is None:
        return tuple(note), (), ()
    # Pair by position index so duplicate texts can never be confused with each other.
    pairing = match_lines(
        [key(item) for item in chart], list(range(len(base))), lambda index: key(base[index])
    )
    paired_base = {index for index in pairing if index is not None}
    added_in_chart = tuple(
        item for item, paired in zip(chart, pairing, strict=True) if paired is None
    )
    removed_in_chart = {
        _normalize_title(key(item))
        for index, item in enumerate(base)
        if index not in paired_base
    }
    note_keys = {_normalize_title(key(item)) for item in note}
    kept_removed = tuple(
        key(item) for item in note if _normalize_title(key(item)) in removed_in_chart
    )
    merged = [item for item in note if _normalize_title(key(item)) not in removed_in_chart]
    kept_added = tuple(
        item for item in added_in_chart if _normalize_title(key(item)) not in note_keys
    )
    merged.extend(kept_added)
    return tuple(merged), tuple(key(item) for item in kept_added), kept_removed


@dataclass(frozen=True, slots=True)
class SOAPSyncReceipt:
    """What one (or several merged) note saves changed in the chart, and how to undo it."""

    patient_id: UUID
    day_id: UUID
    document_id: UUID
    changes: tuple[str, ...]
    groups: frozenset[str]
    is_er: bool
    before: bytes = field(repr=False)
    after_fingerprint: str = field(repr=False)
    conflicts: tuple[str, ...] = ()
    receipt_id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def restore_point(self) -> Patient:
        restored = pickle.loads(self.before)  # bytes produced by this process only
        if not isinstance(restored, Patient):
            raise TypeError("SOAP sync restore point is not a patient.")
        return restored

    @property
    def summary(self) -> str:
        text = " · ".join(self.changes)
        if self.conflicts:
            text += " — also changed outside the note: " + "; ".join(self.conflicts)
        return text


def snapshot(patient: Patient) -> bytes:
    return pickle.dumps(patient, protocol=pickle.HIGHEST_PROTOCOL)


def restore_structure(current: Patient, before: Patient, day_id: UUID) -> None:
    """Copy synced structural parts from ``before`` into ``current`` (text untouched)."""
    current.code_status = before.code_status
    current.acuity = before.acuity
    old_days = {day.id: day for day in before.hospital_days}
    for day in _days_from(current, day_id):
        previous = old_days.get(day.id)
        if previous is None:
            continue
        day.acuity = previous.acuity
        day.restore_structure_from(previous)
