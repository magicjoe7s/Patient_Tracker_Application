"""Atomic, lossless, bidirectional Sandbox checkbox synchronization."""

from datetime import timedelta

from icu_patient_tracker.domain.enums import TaskStatus
from icu_patient_tracker.services.hospital_day_service import HospitalDayService
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.sandbox_service import SandboxService
from icu_patient_tracker.services.task_service import TaskService
from tests.services.test_sandbox_workflow import NOW


def test_sandbox_checkboxes_create_complete_and_reopen_without_duplicates(database_manager):
    factory = database_manager.unit_of_work
    patient = PatientService(factory, now=lambda: NOW).create(name="Bella", species="Canine")
    day = patient.hospital_days[0]
    sandbox = SandboxService(factory, now=lambda: NOW)
    tasks = TaskService(factory)
    draft = "Notes stay intact.\r\n  - [ ] Recheck PCV | r:60m\r\n- [X] Call owner\r\n"
    assert sandbox.save(patient.id, day.id, draft) == draft
    original = tasks.list_for_day(patient.id, day.id)
    assert [(task.title, task.status) for task in original] == [
        ("Recheck PCV", TaskStatus.PENDING), ("Call owner", TaskStatus.COMPLETED)
    ]
    assert original[0].reminder.interval_minutes == 60
    assert all(not task.carry_forward for task in original)
    sandbox.save(patient.id, day.id, draft)
    assert [task.id for task in tasks.list_for_day(patient.id, day.id)] == [
        task.id for task in original
    ]
    checked = draft.replace("- [ ] Recheck", "- [x] Recheck")
    sandbox.save(patient.id, day.id, checked)
    assert tasks.list_for_day(patient.id, day.id)[0].status is TaskStatus.COMPLETED
    sandbox.save(patient.id, day.id, draft)
    assert tasks.list_for_day(patient.id, day.id)[0].status is TaskStatus.PENDING
    tasks.complete_from(patient.id, original[0].id)
    assert sandbox.get(patient.id, day.id) == checked
    tasks.reopen_from(patient.id, original[0].id)
    assert sandbox.get(patient.id, day.id) == draft
    tasks.complete(patient.id, original[0].id)
    assert sandbox.get(patient.id, day.id) == checked
    tasks.reopen(patient.id, original[0].id)
    assert sandbox.get(patient.id, day.id) == draft


def test_only_valid_checkboxes_become_tasks_and_existing_tasks_are_reused(database_manager):
    factory = database_manager.unit_of_work
    patient = PatientService(factory, now=lambda: NOW).create(name="Milo", species="Feline")
    day = patient.hospital_days[0]
    tasks = TaskService(factory)
    existing = tasks.create(patient.id, day.id, title="Call owner")
    sandbox = SandboxService(factory, now=lambda: NOW)
    draft = (
        "Plain notes\n- An ordinary bullet\n- [ ]\n- [ ] #INPUT#\n"
        "```markdown\n- [ ] Example only\n```\n"
        "- [ ] Call owner\n- [ ] call OWNER\n- [ ] POCUS abdomen | r:invalid\n"
    )
    sandbox.save(patient.id, day.id, draft)
    current = tasks.list_for_day(patient.id, day.id)
    assert [task.title for task in current] == ["Call owner", "POCUS abdomen"]
    assert current[0].id == existing.id
    tasks.complete_from(patient.id, existing.id)
    assert sandbox.get(patient.id, day.id) == draft.replace(
        "- [ ] Call owner", "- [x] Call owner"
    ).replace("- [ ] call OWNER", "- [x] call OWNER")
    # Removing a checkbox from notes preserves the independent task record.
    sandbox.save(patient.id, day.id, "Notes only")
    assert len(tasks.list_for_day(patient.id, day.id)) == 2


def test_checkbox_changes_are_scoped_to_the_patient_and_day_forward(database_manager):
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: NOW)
    patient = patients.create(name="Bella", species="Canine")
    other = patients.create(name="Milo", species="Feline")
    sandbox = SandboxService(factory, now=lambda: NOW)
    tasks = TaskService(factory)
    day = patient.hospital_days[0]
    sandbox.save(patient.id, day.id, "- [ ] Recheck PCV | carry")
    sandbox.save(other.id, other.hospital_days[0].id, "- [ ] Recheck PCV")
    later = HospitalDayService(factory).create(patient.id, start_at=NOW + timedelta(days=1))
    sandbox.save(patient.id, later.id, "- [x] Recheck PCV | carry")
    assert tasks.list_for_day(patient.id, day.id)[0].status is TaskStatus.PENDING
    assert tasks.list_for_day(patient.id, later.id)[0].status is TaskStatus.COMPLETED
    assert tasks.list_for_day(other.id, other.hospital_days[0].id)[0].status is TaskStatus.PENDING
    later_task = tasks.list_for_day(patient.id, later.id)[0]
    tasks.reopen_from(patient.id, later_task.id)
    assert sandbox.get(patient.id, later.id) == "- [ ] Recheck PCV | carry"
    assert sandbox.get(patient.id, day.id) == "- [ ] Recheck PCV | carry"


def test_continuing_to_type_a_saved_checkbox_edits_the_same_task(database_manager):
    factory = database_manager.unit_of_work
    patient = PatientService(factory, now=lambda: NOW).create(name="Bella", species="Canine")
    day = patient.hospital_days[0]
    sandbox = SandboxService(factory, now=lambda: NOW)
    tasks = TaskService(factory)
    sandbox.save(patient.id, day.id, "- [ ] Recheck")
    task_id = tasks.list_for_day(patient.id, day.id)[0].id
    sandbox.save(patient.id, day.id, "More notes\n- [ ] Recheck PCV")
    stored = tasks.list_for_day(patient.id, day.id)
    assert len(stored) == 1
    assert stored[0].id == task_id
    assert stored[0].title == "Recheck PCV"
