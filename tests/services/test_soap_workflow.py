"""Database-backed Slice 8 SOAP Markdown and synchronization workflows."""

from datetime import UTC, datetime, timedelta

from icu_patient_tracker.domain.enums import Acuity, CodeStatus, TaskCategory, TaskStatus
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.events import RecordingEventPublisher
from icu_patient_tracker.services.hospital_day_service import HospitalDayService
from icu_patient_tracker.services.instrumentation_service import InstrumentationService
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.problem_service import ProblemService
from icu_patient_tracker.services.soap_service import SOAPService
from icu_patient_tracker.services.task_service import TaskService

START = datetime(2026, 7, 22, 8, tzinfo=UTC)


def test_existing_duplicate_heading_is_repaired_and_persisted_without_replacing_note(
    database_manager: DatabaseManager,
) -> None:
    patients = PatientService(database_manager.unit_of_work, now=lambda: START)
    soap = SOAPService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    day = patient.hospital_days[0]
    document = soap.create(patient.id, day.id, author="Dr. Author")
    original = (
        "# Day #INPUT# ICU hospitalization 2 9a 11/08/2026 - 9a 11/09/2026\r\n"
        "Custom clinical note.  Preserve  spacing.\r\n#INPUT#"
    )
    soap.save_markdown(patient.id, day.id, document.id, original)
    repaired = soap.ensure_markdown(patient.id, day.id, document.id)
    expected = original.replace(
        "# Day #INPUT# ICU hospitalization 2", "# Day 2 ICU hospitalization"
    )
    assert repaired.markdown_text == expected
    assert soap.get(patient.id, day.id, document.id).markdown_text == expected


def test_lossless_markdown_reverse_mapping_and_staff_carry_survive_restart(
    database_manager: DatabaseManager,
) -> None:
    publisher = RecordingEventPublisher()
    factory = database_manager.unit_of_work
    patients = PatientService(factory, publisher, now=lambda: START)
    days = HospitalDayService(factory, publisher)
    problems = ProblemService(factory, publisher)
    tasks = TaskService(factory, publisher)
    soap = SOAPService(factory, publisher)
    patient = patients.create(name="Bella", species="Canine")
    day = patient.hospital_days[0]
    problem = problems.add(patient.id, day.id, title="Anemia")
    diagnostic = tasks.create(
        patient.id,
        day.id,
        title="CBC",
        category=TaskCategory.DIAGNOSTIC,
    )
    document = soap.create(
        patient.id,
        day.id,
        author="Dr. Author",
        daytime_resident="Dr. Day",
    )
    assert document.markdown_text.startswith(
        "# Day 1 ICU Hospitalization (#INPUT# 07/22/2026 \u2013 9a 07/23/2026)"
    )
    edited = (
        document.markdown_text.replace("# Day 1", "# Day 4", 1)
        .replace("**One-Liner:** #INPUT#", "**One-Liner:** Improving")
        .replace(
            "## Active Problem List\n- Anemia",
            "## Active Problem List\n- Regenerative anemia\n   - PCV improved to 28%",
        )
        .replace(
            "### ICU Diagnostics:\n- [ ] CBC",
            "### ICU Diagnostics:\n- CBC: mild anemia",
        )
        .replace(
            "**Pertinent Exam Findings / POCUS**\n- #INPUT#",
            "**Pertinent Exam Findings / POCUS**\n- HR 100 bpm",
            1,
        )
        .replace(
            "*Overnight Primary ICU Resident:* #INPUT#",
            "*Overnight Primary ICU Resident:* Dr. Night",
        )
        .replace("*Faculty:* #INPUT#", "*Faculty:* Dr. Faculty")
    )
    edited += "\n\n## Custom material\nPreserve  two spaces  exactly."

    saved = soap.save_markdown(patient.id, day.id, document.id, edited)

    assert saved.markdown_text == edited
    loaded_patient = patients.get(patient.id)
    loaded_day = days.get(patient.id, day.id)
    assert loaded_patient.one_line_summary == "Improving"
    assert loaded_day.physical_examination == "HR 100 bpm"
    assert loaded_day.clinical_summary == "CBC: mild anemia"
    assert loaded_day.overnight_resident == "Dr. Night"
    assert loaded_day.faculty == "Dr. Faculty"
    assert loaded_day.problem_list.problems[0].id == problem.id
    assert loaded_day.problem_list.problems[0].title == "Regenerative anemia"
    assert loaded_day.problem_list.problems[0].description == "PCV improved to 28%"
    assert loaded_day.tasks[0].id == diagnostic.id
    assert loaded_day.tasks[0].title == "CBC"
    assert loaded_day.tasks[0].status is TaskStatus.PENDING
    assert loaded_day.soap_documents[0].markdown_text == edited

    patients.update_summary(patient.id, code_status=CodeStatus.DNR_ASSIST)
    days.update(patient.id, day.id, acuity=Acuity.CRITICAL)
    next_day = days.create(patient.id, start_at=START + timedelta(days=1))
    assert next_day.acuity is Acuity.UNKNOWN
    next_soap = soap.create(patient.id, next_day.id, author="Dr. Author")
    assert next_soap.markdown_text.startswith(
        "# Day 5 ICU Hospitalization (9a 07/23/2026 \u2013 9a 07/24/2026)"
    )
    assert "**Code Status:** DNR with assist" in next_soap.markdown_text
    assert "**Patient Status:** #INPUT#" in next_soap.markdown_text
    assert "**One-Liner:** Improving" in next_soap.markdown_text
    assert "- Regenerative anemia\n   - PCV improved to 28%" in next_soap.markdown_text
    assert "*Daytime Primary ICU Resident:* Dr. Day" in next_soap.markdown_text
    assert "*Overnight Primary ICU Resident:* Dr. Night" in next_soap.markdown_text
    assert "*Faculty:* Dr. Faculty" in next_soap.markdown_text
    assert next_day.overnight_resident == "Dr. Night"
    assert next_day.faculty == "Dr. Faculty"


def test_completed_diagnostic_uses_plain_soap_bullet_and_survives_round_trip(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: START)
    tasks = TaskService(factory)
    soap = SOAPService(factory)
    patient = patients.create(name="Bella", species="Canine")
    day = patient.hospital_days[0]
    completed = tasks.create(patient.id, day.id, title="CBC", category=TaskCategory.DIAGNOSTIC)
    pending = tasks.create(patient.id, day.id, title="Chemistry", category=TaskCategory.DIAGNOSTIC)
    tasks.complete(patient.id, completed.id)

    document = soap.create(patient.id, day.id, author="Dr. Author")

    assert "- CBC" in document.markdown_text
    assert "- [x] CBC" not in document.markdown_text
    assert "- [ ] Chemistry" in document.markdown_text

    soap.save_markdown(patient.id, day.id, document.id, document.markdown_text)
    reloaded = patients.get(patient.id).hospital_days[0]
    by_title = {task.title: task for task in reloaded.tasks}
    assert by_title["CBC"].status is TaskStatus.COMPLETED
    assert by_title["Chemistry"].status is TaskStatus.PENDING
    assert reloaded.clinical_summary == ""
    assert pending.id == by_title["Chemistry"].id


def test_soap_problem_list_additions_reconcile_into_structured_list(
    database_manager: DatabaseManager,
) -> None:
    publisher = RecordingEventPublisher()
    factory = database_manager.unit_of_work
    patients = PatientService(factory, publisher, now=lambda: START)
    problems = ProblemService(factory, publisher)
    soap = SOAPService(factory, publisher)
    patient = patients.create(name="Milo", species="Feline")
    day = patient.hospital_days[0]
    problems.add(patient.id, day.id, title="Anemia")
    document = soap.create(patient.id, day.id, author="Dr. Author")
    edited = document.markdown_text.replace(
        "## Active Problem List\n- Anemia",
        "## Active Problem List\n- Anemia\n- New ambiguous problem",
    )

    soap.save_markdown(patient.id, day.id, document.id, edited)

    loaded = patients.get(patient.id)
    assert [problem.title for problem in loaded.hospital_days[0].problem_list.problems] == [
        "Anemia",
        "New ambiguous problem",
    ]
    assert loaded.hospital_days[0].soap_documents[0].markdown_text == edited


def test_clearing_mapped_soap_lists_clears_structured_records(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: START)
    problems = ProblemService(factory)
    tasks = TaskService(factory)
    instrumentation = InstrumentationService(factory)
    soap = SOAPService(factory)
    patient = patients.create(name="Milo", species="Feline")
    day = patient.hospital_days[0]
    problems.add(patient.id, day.id, title="Anemia")
    tasks.create(patient.id, day.id, title="CBC", category=TaskCategory.DIAGNOSTIC)
    instrumentation.replace_active_lines(patient.id, day.id, ("PIV — left cephalic",))
    document = soap.create(patient.id, day.id, author="Dr. Author")

    cleared = (
        document.markdown_text.replace(
            "## Active Problem List\n- Anemia", "## Active Problem List\n"
        )
        .replace("### ICU Diagnostics:\n- [ ] CBC", "### ICU Diagnostics:\n")
        .replace(
            "### Instrumentation\n- PIV — left cephalic",
            "### Instrumentation\n",
        )
    )
    soap.save_markdown(patient.id, day.id, document.id, cleared)

    loaded = patients.get(patient.id).hospital_days[0]
    assert loaded.problem_list.active_problems == ()
    assert loaded.instrumentation.active_devices == ()
    assert tuple(task for task in loaded.tasks if task.category is TaskCategory.DIAGNOSTIC) == ()
