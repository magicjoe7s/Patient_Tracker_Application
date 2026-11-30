"""Guided rounds remain canonical, durable, and idempotent."""

from datetime import UTC, datetime, timedelta

from icu_patient_tracker.domain.enums import (
    DocumentStatus,
    RoundPromotionType,
    RoundShiftType,
    SOAPDocumentType,
    TaskBucket,
    TaskStatus,
)
from icu_patient_tracker.domain.soap_document import SOAPDocument
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.rounds_service import RoundsService


def test_overnight_rounds_persist_rechecks_notes_and_idempotent_soap(
    database_manager: DatabaseManager,
) -> None:
    patients = PatientService(database_manager.unit_of_work)
    rounds = RoundsService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine", one_line_summary="Stable")
    shift_id = rounds.start(
        RoundShiftType.OVERNIGHT, started_at=datetime(2026, 9, 9, 20, tzinfo=UTC)
    )
    row = rounds.rows(shift_id)[0]
    note = rounds.add_note(patient.id, row.review_id, "MAP improved after fluid bolus")
    rounds.promote(patient.id, row.review_id, note.id, RoundPromotionType.SOAP)
    next_check = datetime.now(UTC) + timedelta(minutes=60)

    rounds.mark_reviewed(
        patient.id,
        row.review_id,
        ("one_liner", "problems", "tasks", "diagnostics", "devices"),
        review_update="Comfortable and resting",
        next_check_at=next_check,
    )

    persisted, review = rounds.review(patient.id, row.review_id)
    assert review.latest_pass is not None
    assert review.latest_pass.next_check_at == next_check
    recheck = next(task for task in persisted.hospital_days[-1].tasks if task.source)
    assert recheck.bucket is TaskBucket.OVERNIGHT

    rounds.end(shift_id)
    first = patients.get(patient.id).hospital_days[-1].soap_documents[-1].markdown_text
    rounds.end(shift_id)
    second = patients.get(patient.id).hospital_days[-1].soap_documents[-1].markdown_text
    assert "## Overnight Course" in first
    assert "MAP improved after fluid bolus" in first
    assert "Comfortable and resting" in first
    assert second == first


def test_new_admission_is_appended_without_changing_saved_order(
    database_manager: DatabaseManager,
) -> None:
    patients = PatientService(database_manager.unit_of_work)
    rounds = RoundsService(database_manager.unit_of_work)
    first = patients.create(name="Bella", species="Canine")
    shift_id = rounds.start(RoundShiftType.DAY)
    second = patients.create(name="Milo", species="Feline")

    rounds.ensure_roster(shift_id)

    rows = rounds.rows(shift_id)
    assert [row.patient_id for row in rows] == [first.id, second.id]


def test_next_pass_completes_prior_recheck_and_rebinding_preserves_history(
    database_manager: DatabaseManager,
) -> None:
    patients = PatientService(database_manager.unit_of_work)
    rounds = RoundsService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    shift_id = rounds.start(RoundShiftType.OVERNIGHT)
    original = rounds.rows(shift_id)[0]
    first_pass = rounds.mark_reviewed(
        patient.id,
        original.review_id,
        (),
        next_check_at=datetime.now(UTC) + timedelta(minutes=30),
    )

    rounds.mark_reviewed(patient.id, original.review_id, (), next_check_at=None)
    persisted, review = rounds.review(patient.id, original.review_id)
    prior_task = persisted.hospital_days[-1].get_task(first_pass.recheck_task_id)
    assert prior_task.status is TaskStatus.COMPLETED
    assert len(review.passes) == 2

    rebound = rounds.rebind(patient.id, original.review_id, persisted.hospital_days[-1].id)
    assert rebound.id == original.review_id
    assert rebound.segment == 1


def test_day_shift_does_not_publish_and_overnight_does_not_mutate_finalized_soap(
    database_manager: DatabaseManager,
) -> None:
    patients = PatientService(database_manager.unit_of_work)
    rounds = RoundsService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")

    day_shift = rounds.start(RoundShiftType.DAY)
    day_row = rounds.rows(day_shift)[0]
    rounds.mark_reviewed(patient.id, day_row.review_id, (), review_update="Day update")
    rounds.end(day_shift)
    assert not patients.get(patient.id).hospital_days[-1].soap_documents

    patient = patients.get(patient.id)
    hospital_day = patient.hospital_days[-1]
    finalized = SOAPDocument(
        patient.id,
        hospital_day.id,
        SOAPDocumentType.DAILY,
        "Clinician",
        markdown_text="Existing finalized note",
    )
    finalized.finalize()
    hospital_day.add_soap_document(finalized)
    with database_manager.unit_of_work() as unit:
        unit.patients.save(patient)

    night_shift = rounds.start(RoundShiftType.OVERNIGHT)
    night_row = rounds.rows(night_shift)[0]
    rounds.mark_reviewed(patient.id, night_row.review_id, (), review_update="Night update")
    rounds.end(night_shift)

    documents = patients.get(patient.id).hospital_days[-1].soap_documents
    assert len(documents) == 2
    assert next(
        item for item in documents if item.status is DocumentStatus.FINALIZED
    ).markdown_text == ("Existing finalized note")
    assert "Night update" in next(item for item in documents if item.is_editable).markdown_text
