"""Merge a reviewed legacy-v13 pair into an existing tracker database.

This utility is intentionally strict: source fingerprints must be confirmed, duplicate
MRNs are merged only when their patient-level content agrees, and overlaps with the
target require an explicit MRN allowlist. All writes occur in one transaction after a
verified backup is created.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, text

from icu_patient_tracker.domain.enums import AdmissionStatus
from icu_patient_tracker.persistence.backup import BackupManager
from icu_patient_tracker.persistence.clinical_capture import capture
from icu_patient_tracker.persistence.clinical_payload import decode_patient, encode_patient
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.persistence.legacy_import import LegacyV13Importer
from icu_patient_tracker.persistence.legacy_v13 import (
    LegacyDataset,
    LegacyPatient,
    LegacyV13Parser,
)
from icu_patient_tracker.persistence.mapping import patient_to_record
from icu_patient_tracker.persistence.orm_models import (
    DeviceRecord,
    HospitalDayRecord,
    PatientRecord,
    ProblemRecord,
    ReminderRecord,
    SOAPDocumentRecord,
    TaskRecord,
)


class ReviewedMergeError(RuntimeError):
    """The reviewed merge policy does not match the supplied files or target."""


def _fingerprint(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def _patient_fields(patient: LegacyPatient) -> tuple[object, ...]:
    return (
        patient.status,
        patient.acuity,
        patient.code_status,
        patient.problem_list,
        patient.one_liner,
        patient.blood_type,
        patient.patient_todo,
        patient.patient_pending,
        patient.patient_pocus,
    )


def _normalized_name(value: str) -> str:
    return " ".join(value.casefold().split())


def normalize_duplicate_mrns(dataset: LegacyDataset) -> tuple[LegacyDataset, tuple[str, ...]]:
    """Merge only obviously duplicated archive identities with matching content."""
    grouped: dict[str, list[LegacyPatient]] = defaultdict(list)
    for patient in dataset.patients:
        if patient.mrn is not None:
            grouped[patient.mrn].append(patient)
    duplicates = tuple(group for group in grouped.values() if len(group) > 1)
    if not duplicates:
        return dataset, ()

    archive_patients = list(dataset.archive.patients)
    archive_days = list(dataset.archive.days)
    alias_identities: list[str] = []
    for group in duplicates:
        names = {_normalized_name(patient.name) for patient in group}
        fields = {_patient_fields(patient) for patient in group}
        if (
            len(names) != 1
            or len(fields) != 1
            or any(patient.source_file != dataset.archive.path.name for patient in group)
        ):
            raise ReviewedMergeError("duplicate-mrn-requires-manual-resolution")
        ordered = sorted(group, key=lambda patient: patient.source_line)
        keeper, aliases = ordered[0], ordered[1:]
        alias_ids = {patient.legacy_id for patient in aliases}
        combined_order = tuple(
            sorted(
                (day for patient in ordered for day in patient.day_order),
                key=LegacyV13Importer._day_date,
            )
        )
        merged = replace(keeper, name=keeper.name.title(), day_order=combined_order)
        archive_patients = [
            merged if patient.legacy_id == keeper.legacy_id else patient
            for patient in archive_patients
            if patient.legacy_id not in alias_ids
        ]
        archive_days = [
            replace(day, patient_legacy_id=keeper.legacy_id)
            if day.patient_legacy_id in alias_ids
            else day
            for day in archive_days
        ]
        alias_identities.extend(patient.legacy_id for patient in aliases)

    archive = replace(
        dataset.archive,
        patients=tuple(archive_patients),
        days=tuple(archive_days),
    )
    normalized = LegacyDataset(dataset.main, archive)
    LegacyV13Parser._validate_dataset(normalized)
    return normalized, tuple(alias_identities)


def _reidentify(payload: Any, old_id: UUID, new_id: UUID) -> Any:
    if isinstance(payload, list):
        return [_reidentify(item, old_id, new_id) for item in payload]
    if not isinstance(payload, dict):
        return payload
    if payload == {"type": "UUID", "value": str(old_id)}:
        return {"type": "UUID", "value": str(new_id)}
    return {key: _reidentify(value, old_id, new_id) for key, value in payload.items()}


def _counts(session: Any) -> dict[str, int]:
    models = {
        "patients": PatientRecord,
        "days": HospitalDayRecord,
        "tasks": TaskRecord,
        "problems": ProblemRecord,
        "soap": SOAPDocumentRecord,
        "devices": DeviceRecord,
        "reminders": ReminderRecord,
    }
    return {
        name: int(session.scalar(select(func.count()).select_from(model)) or 0)
        for name, model in models.items()
    }


def merge(
    main_path: Path,
    archive_path: Path,
    target_path: Path,
    backup_directory: Path,
    *,
    confirmation: str,
    merge_existing_mrns: set[str],
    home_mrns: set[str],
) -> dict[str, object]:
    parser = LegacyV13Parser()
    original = LegacyDataset(
        parser.parse_file(main_path, expected_role="main"),
        parser.parse_file(archive_path, expected_role="archive"),
    )
    expected = f"{original.main.fingerprint}:{original.archive.fingerprint}"
    if confirmation.strip().upper() != expected:
        raise ReviewedMergeError("source-confirmation-mismatch")
    dataset, alias_identities = normalize_duplicate_mrns(original)
    mapped = LegacyV13Importer(timezone_name="America/New_York")._map_dataset(dataset)
    mapped_by_mrn = {patient.mrn: patient for patient in mapped.patients if patient.mrn}
    if home_mrns - set(mapped_by_mrn):
        raise ReviewedMergeError("home-override-mrn-not-found")
    for mrn in home_mrns:
        patient = mapped_by_mrn[mrn]
        if patient.admission_status is AdmissionStatus.ADMITTED:
            patient.change_admission_status(AdmissionStatus.DISCHARGED)
        elif patient.admission_status is not AdmissionStatus.DISCHARGED:
            raise ReviewedMergeError("home-override-conflicts-with-source-status")
        patient.set_active_order(0)

    manager = DatabaseManager(target_path)
    manager.initialize()
    backup = BackupManager(target_path, backup_directory, retention_count=20).create_backup(
        label="pre_legacy_merge"
    )
    run_id = uuid4().hex
    try:
        with manager.unit_of_work() as unit:
            session = unit._require_session()
            if session.scalar(
                text(
                    "SELECT 1 FROM legacy_import_runs "
                    "WHERE main_sha256=:main AND archive_sha256=:archive"
                ),
                {"main": original.main.fingerprint, "archive": original.archive.fingerprint},
            ):
                raise ReviewedMergeError("source-pair-already-imported")
            before = _counts(session)
            identity_remap: dict[UUID, UUID] = {}
            actual_overlaps: set[str] = set()
            for patient in mapped.patients:
                if patient.mrn is not None and unit.patients.mrn_exists(patient.mrn):
                    actual_overlaps.add(patient.mrn)
                    if patient.mrn not in merge_existing_mrns:
                        raise ReviewedMergeError("unexpected-existing-mrn")
                    current = unit.patients.get_by_mrn(patient.mrn)
                    imported_id = patient.id
                    payload = _reidentify(encode_patient(patient), imported_id, current.id)
                    reidentified = decode_patient(payload, current.id)
                    if reidentified is None:
                        raise ReviewedMergeError("patient-reidentification-failed")
                    current_dates = {day.calendar_date for day in current.hospital_days}
                    imported_dates = {day.calendar_date for day in reidentified.hospital_days}
                    if current_dates & imported_dates:
                        raise ReviewedMergeError("existing-patient-day-date-conflict")
                    if (
                        current_dates
                        and imported_dates
                        and min(imported_dates) < max(current_dates)
                    ):
                        raise ReviewedMergeError("existing-patient-merge-is-not-append-only")

                    # Append the reviewed historical days without replacing the existing
                    # patient graph. Full replacement can temporarily invalidate guided-
                    # rounds foreign keys; appending leaves profile and rounds rows intact.
                    start_number = len(current.hospital_days) + 1
                    for offset, day in enumerate(reidentified.hospital_days):
                        day.assign_day_number(start_number + offset)
                    detached = patient_to_record(reidentified)
                    imported_days = list(detached.hospital_days)
                    detached.hospital_days = []
                    existing_record = session.get(PatientRecord, current.id)
                    if existing_record is None:
                        raise ReviewedMergeError("existing-patient-disappeared")
                    for day_record in imported_days:
                        day_record.patient = existing_record
                        session.add(day_record)
                    session.flush()
                    session.expire_all()
                    capture(session, current.id, unit.patients.get(current.id))
                    identity_remap[imported_id] = current.id
                else:
                    unit.patients.add(patient)
            if actual_overlaps != merge_existing_mrns:
                raise ReviewedMergeError("expected-existing-mrn-not-found")

            after = _counts(session)
            expected_delta = {
                "patients": mapped.counts.patient_count - len(merge_existing_mrns),
                "days": mapped.counts.day_count,
                "tasks": mapped.counts.task_count,
                "problems": mapped.counts.problem_count,
                "soap": mapped.counts.soap_count,
                "devices": mapped.counts.device_count,
                "reminders": mapped.counts.reminder_count,
            }
            actual_delta = {name: after[name] - before[name] for name in before}
            if actual_delta != expected_delta:
                raise ReviewedMergeError("post-import-reconciliation-failed")

            session.execute(
                text(
                    "INSERT INTO legacy_import_runs "
                    "(id, main_sha256, archive_sha256, source_version, imported_at, "
                    "patient_count, day_count, task_count, problem_count, soap_count, "
                    "device_count, reminder_count, setting_count, warning_count) VALUES "
                    "(:id, :main, :archive, 13, :at, :patients, :days, :tasks, :problems, "
                    ":soap, :devices, :reminders, :settings, :warnings)"
                ),
                {
                    "id": run_id,
                    "main": original.main.fingerprint,
                    "archive": original.archive.fingerprint,
                    "at": datetime.now(UTC).isoformat(),
                    "patients": mapped.counts.patient_count,
                    "days": mapped.counts.day_count,
                    "tasks": mapped.counts.task_count,
                    "problems": mapped.counts.problem_count,
                    "soap": mapped.counts.soap_count,
                    "devices": mapped.counts.device_count,
                    "reminders": mapped.counts.reminder_count,
                    "settings": mapped.counts.setting_count,
                    "warnings": len(mapped.warnings) + (1 if alias_identities else 0),
                },
            )
            identity_rows = [
                {
                    "run": run_id,
                    "kind": kind,
                    "legacy": LegacyV13Importer._identity_hash(identity),
                    "target": identity_remap.get(target, target).hex,
                }
                for kind, identity, target in mapped.identities
            ]
            if alias_identities:
                duplicate_target = next(
                    target
                    for kind, _identity, target in mapped.identities
                    if kind == "patient"
                    and any(
                        patient.id == target and patient.name.casefold() == "beau greer"
                        for patient in mapped.patients
                    )
                )
                identity_rows.extend(
                    {
                        "run": run_id,
                        "kind": "patient_alias",
                        "legacy": LegacyV13Importer._identity_hash(identity),
                        "target": identity_remap.get(duplicate_target, duplicate_target).hex,
                    }
                    for identity in alias_identities
                )
            session.execute(
                text(
                    "INSERT INTO legacy_identity_map "
                    "(import_run_id, entity_type, legacy_identity_sha256, target_uuid) "
                    "VALUES (:run, :kind, :legacy, :target)"
                ),
                identity_rows,
            )
    finally:
        manager.dispose()

    if _fingerprint(main_path) != original.main.fingerprint or _fingerprint(
        archive_path
    ) != original.archive.fingerprint:
        raise ReviewedMergeError("source-files-changed-during-import")
    return {
        "imported": True,
        "run_id": run_id,
        "backup_path": str(backup),
        "source_fingerprints": {
            "main": original.main.fingerprint,
            "archive": original.archive.fingerprint,
        },
        "import_counts": asdict(mapped.counts),
        "new_patient_count": mapped.counts.patient_count - len(merge_existing_mrns),
        "merged_existing_mrns": sorted(merge_existing_mrns),
        "forced_home_mrns": sorted(home_mrns),
        "warning_codes": sorted(
            {*mapped.warnings, *(('duplicate-mrn-merged',) if alias_identities else ())}
        ),
        "reconciled": True,
    }


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("main_file", type=Path)
    parser.add_argument("archive_file", type=Path)
    parser.add_argument("target_database", type=Path)
    parser.add_argument("--backup-directory", required=True, type=Path)
    parser.add_argument("--confirm", required=True)
    parser.add_argument("--merge-existing-mrn", action="append", default=[])
    parser.add_argument("--home-mrn", action="append", default=[])
    values = parser.parse_args(arguments)
    try:
        report = merge(
            values.main_file,
            values.archive_file,
            values.target_database,
            values.backup_directory,
            confirmation=values.confirm,
            merge_existing_mrns=set(values.merge_existing_mrn),
            home_mrns=set(values.home_mrn),
        )
    except (ReviewedMergeError, OSError, ValueError) as error:
        print(json.dumps({"imported": False, "error": str(error)}, indent=2))
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
