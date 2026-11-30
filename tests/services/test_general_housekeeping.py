"""Housekeeping lives in a General pile that belongs to no patient."""

from datetime import UTC, datetime

from icu_patient_tracker.domain.enums import ClinicalPriority, TaskCategory, TaskStatus
from icu_patient_tracker.domain.general_task import GENERAL_ID
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.general_task_service import GeneralTaskService
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.task_service import TaskService

NOW = datetime(2026, 11, 27, 9, tzinfo=UTC)


def _file_under_patient(
    database_manager: DatabaseManager, patient_id, title: str, *, done: bool = False
) -> Task:
    """Simulate housekeeping saved under a patient by an older version of the app."""
    with database_manager.unit_of_work() as unit_of_work:
        patient = unit_of_work.patients.get(patient_id)
        day = patient.hospital_days[0]
        task = Task(
            patient.id,
            day.id,
            title,
            description="bed 4",
            priority=ClinicalPriority.URGENT,
            category=TaskCategory.HOUSEKEEPING,
            carry_forward=False,
        )
        if done:
            task.complete(NOW)
        day.add_task(task)
        unit_of_work.patients.save(patient)
    return task


def test_existing_patient_housekeeping_moves_to_general_pile(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory)
    bella = patients.create(name="Bella", species="Canine")
    clinical = TaskService(factory).create(
        bella.id, bella.hospital_days[0].id, title="Recheck PCV"
    )
    open_item = _file_under_patient(database_manager, bella.id, "Tell nights about bed 4")
    done_item = _file_under_patient(database_manager, bella.id, "Restock", done=True)
    general = GeneralTaskService(factory)

    assert general.adopt_patient_housekeeping() == 2
    assert general.adopt_patient_housekeeping() == 0

    remaining = patients.get(bella.id).hospital_days[0].tasks
    assert [task.id for task in remaining] == [clinical.id]
    moved = {task.id: task for task in general.list()}
    assert set(moved) == {open_item.id, done_item.id}
    assert moved[open_item.id].status is TaskStatus.PENDING
    assert moved[open_item.id].priority is ClinicalPriority.URGENT
    assert moved[open_item.id].description == "From Bella: bed 4"
    assert moved[done_item.id].status is TaskStatus.COMPLETED
    assert moved[done_item.id].completed_at == NOW
    assert all(task.patient_id == GENERAL_ID for task in moved.values())
    assert [task.id for task in general.list(include_completed=False)] == [open_item.id]


def test_general_items_can_be_checked_off_edited_and_deleted(
    database_manager: DatabaseManager,
) -> None:
    general = GeneralTaskService(database_manager.unit_of_work)
    item = general.add("Tell nights about the cat in iso")

    general.complete(item.id, at=NOW)
    assert general.list()[0].status is TaskStatus.COMPLETED
    general.reopen(item.id)
    general.update(item.id, title="Tell nights about the cat in ISO 2")
    stored = general.list()[0]
    assert stored.status is TaskStatus.PENDING and stored.completed_at is None
    assert stored.title == "Tell nights about the cat in ISO 2"

    general.delete(item.id)
    assert general.list() == ()
