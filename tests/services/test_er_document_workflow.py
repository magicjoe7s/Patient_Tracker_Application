"""ER APSO/progress templates and shared clinical-data workflows."""

from datetime import UTC, datetime, timedelta

from icu_patient_tracker.domain.enums import CareMode, SOAPDocumentType, TaskCategory
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.er_document_mapping import ERDocumentMapper
from icu_patient_tracker.services.hospital_day_service import HospitalDayService
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.problem_service import ProblemService
from icu_patient_tracker.services.soap_service import SOAPService
from icu_patient_tracker.services.task_service import TaskService

START = datetime(2026, 10, 1, 8, tzinfo=UTC)


def test_er_templates_use_selected_day_patient_ordinal_and_configured_signature(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: START)
    signature = ["Dr. Example, D.V.M."]
    soap = SOAPService(factory, er_mapper=ERDocumentMapper(signature=lambda: signature[0]))
    patient = patients.create(name="Bella", species="Canine", care_mode=CareMode.ER)
    day = patient.hospital_days[0]

    assert day.soap_documents == ()
    apso = soap.create(
        patient.id, day.id, author="Dr. Other", document_type=SOAPDocumentType.ADMISSION
    )
    progress = soap.create(
        patient.id, day.id, author="Dr. Other", document_type=SOAPDocumentType.PROGRESS
    )

    assert apso.markdown_text.startswith("## Assessment and Plan 10/01/2026")
    assert "Bella presented to NCSU SAER on 10/01/2026 for #INPUT#." in apso.markdown_text
    assert "#INPUT#[**Additional active problems** /None /#INPUT#]" in apso.markdown_text
    assert (
        "#INPUT#[Location /right forelimb /left forelimb /right hindlimb "
        "/left hindlimb /tail]"
    ) in apso.markdown_text
    assert (
        "#INPUT#[- /Discharge for monitoring at home /Hospitalization with transfer "
        "to #INPUT# /Euthanasia]"
    ) in apso.markdown_text
    assert apso.markdown_text.endswith("Dr. Example, D.V.M.")
    assert progress.markdown_text.startswith(
        "## ECC Inpatient Progress Note Day 1 Hospitalization - 10/01/2026"
    )
    assert progress.markdown_text.endswith("Dr. Example, D.V.M. 10/01/2026")
    # A blank signature leaves a fill-in field rather than anyone's name.
    signature[0] = "  "
    blank = soap.create(
        patient.id, day.id, author="Dr. Other", document_type=SOAPDocumentType.PROGRESS
    )
    assert blank.markdown_text.endswith("#INPUT# 10/01/2026")


def test_er_progress_reverse_maps_problems_and_diagnostics(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: START)
    soap = SOAPService(factory)
    patient = patients.create(name="Bella", species="Canine", care_mode=CareMode.ER)
    day = patient.hospital_days[0]
    progress = soap.create(
        patient.id, day.id, author="Dr. Evans", document_type=SOAPDocumentType.PROGRESS
    )
    edited = progress.markdown_text.replace(
        "- **#INPUT#**\n - *DDx* - #INPUT#\n - *Assessment* - #INPUT# ",
        "- **Shock**\n - *DDx* - hypovolemic vs distributive\n - *Assessment* - Fluid responsive",
        1,
    ).replace("*Diagnostic tests*\n- #INPUT# ", "*Diagnostic tests*\n- CBC: PCV 28%", 1)

    soap.save_markdown(patient.id, day.id, progress.id, edited)
    loaded = patients.get(patient.id).hospital_days[0]

    assert [
        (item.title, item.description, item.assessment)
        for item in loaded.problem_list.problems
    ] == [("Shock", "hypovolemic vs distributive", "Fluid responsive")]
    diagnostics = [item for item in loaded.tasks if item.category is TaskCategory.DIAGNOSTIC]
    assert [(item.title, item.diagnostic_result.result_text) for item in diagnostics] == [
        ("CBC", "PCV 28%")
    ]


def test_er_new_day_starts_without_problems_but_carries_tasks_and_devices(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: START)
    problems = ProblemService(factory)
    tasks = TaskService(factory)
    days = HospitalDayService(factory)
    patient = patients.create(name="Bella", species="Canine", care_mode=CareMode.ER)
    first = patient.hospital_days[0]
    problems.add(patient.id, first.id, title="Shock")
    tasks.create(patient.id, first.id, title="Recheck lactate", category=TaskCategory.DIAGNOSTIC)

    second = days.create(
        patient.id,
        start_at=START + timedelta(days=1),
        carry_problems=False,
    )

    assert second.problem_list.active_problems == ()
    assert [item.title for item in second.tasks] == ["Recheck lactate"]
    assert second.soap_documents == ()


def test_er_upload_state_is_independent_per_document(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: START)
    soap = SOAPService(factory)
    patient = patients.create(name="Bella", species="Canine", care_mode=CareMode.ER)
    day = patient.hospital_days[0]
    apso = soap.create(
        patient.id, day.id, author="Dr. Evans", document_type=SOAPDocumentType.ADMISSION
    )
    progress = soap.create(
        patient.id, day.id, author="Dr. Evans", document_type=SOAPDocumentType.PROGRESS
    )

    soap.set_emr_uploaded(patient.id, day.id, apso.id, True)
    loaded = patients.get(patient.id).hospital_days[0]
    assert [item.emr_uploaded for item in loaded.soap_documents] == [True, False]
    assert loaded.emr_uploaded is True

    soap.set_emr_uploaded(patient.id, day.id, progress.id, True)
    loaded = patients.get(patient.id).hospital_days[0]
    assert [item.emr_uploaded for item in loaded.soap_documents] == [True, True]
    assert loaded.emr_uploaded is True


def test_problem_removal_retains_valid_references_in_historical_note_types(
    database_manager: DatabaseManager,
) -> None:
    factory = database_manager.unit_of_work
    patients = PatientService(factory, now=lambda: START)
    problems = ProblemService(factory)
    soap = SOAPService(factory)
    patient = patients.create(name="Bella", species="Canine", care_mode=CareMode.ICU)
    day = patient.hospital_days[0]
    problems.add(patient.id, day.id, title="Shock")
    problems.add(patient.id, day.id, title="Anemia")
    daily = soap.create(patient.id, day.id, author="Clinician")
    patients.change_care_mode(patient.id, CareMode.HOSPITALIST)
    progress = soap.create(
        patient.id, day.id, author="Clinician", document_type=SOAPDocumentType.PROGRESS
    )
    markdown = progress.markdown_text.replace(
        "- **Anemia**\n - *DDx* - #INPUT#\n - *Assessment* - #INPUT#", ""
    )
    soap.save_markdown(patient.id, day.id, progress.id, markdown)
    loaded = patients.get(patient.id).hospital_days[0]
    assert [p.title for p in loaded.problem_list.active_problems] == ["Shock"]
    valid_ids = {p.id for p in loaded.problem_list.problems}
    assert all(set(note.problem_ids) <= valid_ids for note in loaded.soap_documents)
    assert any(note.id == daily.id for note in loaded.soap_documents)
