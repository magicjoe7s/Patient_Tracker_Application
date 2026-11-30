"""Transactional scribe-rounds import behavior."""

import pytest

from icu_patient_tracker.domain.enums import RoundShiftType, TaskBucket
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.exceptions import InvalidOperationError
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.rounds_service import RoundsService
from icu_patient_tracker.services.scribe_rounds_parser import parse_scribe_rounds
from icu_patient_tracker.services.scribe_rounds_service import ScribeRoundsService

SOURCE = """ROUNDS — AUG 27

UNASSIGNED

• Bella — Watcher
  Status: Improving
  Treatments & Meds: Fluids
  Plan: Recheck PCV; Call owner
  Updates: Eating
• Unknown Patient
  Status: No census match
  Plan: Recheck examination
"""


def test_import_preserves_source_adds_round_note_and_deduplicated_tasks(
    database_manager: DatabaseManager,
) -> None:
    patients = PatientService(database_manager.unit_of_work)
    rounds = RoundsService(database_manager.unit_of_work)
    imports = ScribeRoundsService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    existing = patient.hospital_days[0]
    shift_id = rounds.start(RoundShiftType.OVERNIGHT)
    document = parse_scribe_rounds(SOURCE)

    imported = imports.import_document(
        document,
        {0: patient.id, 1: None},
        rounds_date=existing.calendar_date,
        shift_type=RoundShiftType.OVERNIGHT,
        shift_id=shift_id,
    )

    assert imported.source_text == SOURCE.strip()
    assert len(imported.entries) == 2
    assert imported.entries[1].matched_patient_id is None
    stored = patients.get(patient.id)
    assert [task.title for task in stored.hospital_days[0].tasks] == [
        "Recheck PCV",
        "Call owner",
    ]
    assert all(task.bucket is TaskBucket.OVERNIGHT for task in stored.hospital_days[0].tasks)
    assert "## Bella" in stored.round_reviews[0].notes[0].text
    history = imports.list_for_patient(patient.id)
    assert history[0].source_text == SOURCE.strip()
    assert history[0].entries[0].task_ids == tuple(
        task.id for task in stored.hospital_days[0].tasks
    )

    with pytest.raises(InvalidOperationError, match="already imported"):
        imports.import_document(
            document,
            {0: patient.id},
            rounds_date=existing.calendar_date,
            shift_type=RoundShiftType.OVERNIGHT,
            shift_id=shift_id,
        )
