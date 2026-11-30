"""Two-way SOAP sync keeps each problem's details attached to the right problem."""

from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.instrumentation_service import reconcile_instrumentation_lines
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.problem_service import ProblemService
from icu_patient_tracker.services.soap_mapping import ParsedSOAP
from icu_patient_tracker.services.soap_service import SOAPService


class _Document:
    def set_problem_references(self, _ids: tuple[object, ...]) -> None:
        return None


def _seed(database_manager: DatabaseManager) -> tuple[PatientService, ProblemService, object]:
    patients = PatientService(database_manager.unit_of_work)
    problems = ProblemService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    day = patients.get(patient.id).hospital_days[-1]
    for title, plan in (
        ("AKI", "fluids 2x maintenance"),
        ("Aspiration pneumonia", "ampicillin-sulbactam"),
        ("Hypoglycemia", "dextrose CRI"),
    ):
        problems.add(patient.id, day.id, title=title, plan=plan)
    return patients, problems, (patient.id, day.id)


def _apply(database_manager: DatabaseManager, ids: object, lines: tuple[str, ...]) -> None:
    patient_id, _day_id = ids  # type: ignore[misc]
    with database_manager.unit_of_work() as unit_of_work:
        patient = unit_of_work.patients.get(patient_id)
        day = patient.hospital_days[-1]
        SOAPService._synchronize_problem_titles(
            _Document(), patient, day, ParsedSOAP(problems=lines)  # type: ignore[arg-type]
        )
        unit_of_work.patients.save(patient)


def test_inserting_a_problem_at_the_top_keeps_existing_plans(
    database_manager: DatabaseManager,
) -> None:
    _patients, problems, ids = _seed(database_manager)
    _apply(
        database_manager, ids, ("Seizures", "AKI", "Aspiration pneumonia", "Hypoglycemia")
    )
    stored = {problem.title: problem.plan for problem in problems.list(*ids)}  # type: ignore[arg-type]
    assert stored == {
        "Seizures": "",
        "AKI": "fluids 2x maintenance",
        "Aspiration pneumonia": "ampicillin-sulbactam",
        "Hypoglycemia": "dextrose CRI",
    }


def test_reordering_and_renaming_keep_plans(database_manager: DatabaseManager) -> None:
    _patients, problems, ids = _seed(database_manager)
    _apply(database_manager, ids, ("Hypoglycemia", "AKI - improving", "Aspiration pneumonia"))
    stored = [(problem.title, problem.plan) for problem in problems.list(*ids)]  # type: ignore[arg-type]
    assert stored == [
        ("Hypoglycemia", "dextrose CRI"),
        ("AKI - improving", "fluids 2x maintenance"),
        ("Aspiration pneumonia", "ampicillin-sulbactam"),
    ]


def test_inserted_device_line_keeps_existing_device_identity(
    database_manager: DatabaseManager,
) -> None:
    patients = PatientService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    with database_manager.unit_of_work() as unit_of_work:
        loaded = unit_of_work.patients.get(patient.id)
        day = loaded.hospital_days[-1]
        reconcile_instrumentation_lines(day, ("Arterial line", "Urinary catheter"))
        unit_of_work.patients.save(loaded)
        original = {device_id.anatomical_location: device_id.id for device_id in
                    day.instrumentation.active_devices}
    with database_manager.unit_of_work() as unit_of_work:
        loaded = unit_of_work.patients.get(patient.id)
        day = loaded.hospital_days[-1]
        reconcile_instrumentation_lines(
            day, ("NG tube", "Arterial line", "Urinary catheter")
        )
        unit_of_work.patients.save(loaded)
        after = {device.anatomical_location: device.id for device in
                 day.instrumentation.active_devices}
    assert after["Arterial line"] == original["Arterial line"]
    assert after["Urinary catheter"] == original["Urinary catheter"]
    assert "NG tube" in after


def test_er_note_insertion_keeps_each_problem_assessment(
    database_manager: DatabaseManager,
) -> None:
    from icu_patient_tracker.services.er_document_mapping import (
        ERProblemEntry,
        ParsedERDocument,
    )

    patients = PatientService(database_manager.unit_of_work)
    problems = ProblemService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    day_id = patients.get(patient.id).hospital_days[-1].id
    problems.add(patient.id, day_id, title="Vomiting", assessment="likely GI")
    problems.add(patient.id, day_id, title="Hypokalemia", assessment="supplement")
    with database_manager.unit_of_work() as unit_of_work:
        loaded = unit_of_work.patients.get(patient.id)
        day = loaded.hospital_days[-1]
        SOAPService._synchronize_er(
            _Document(),  # type: ignore[arg-type]
            loaded,
            day,
            ParsedERDocument(
                problems=(
                    ERProblemEntry("Seizure"),
                    ERProblemEntry("Vomiting"),
                    ERProblemEntry("Hypokalemia"),
                )
            ),
        )
        unit_of_work.patients.save(loaded)
    stored = {problem.title: problem.assessment for problem in problems.list(patient.id, day_id)}
    assert stored == {"Seizure": "", "Vomiting": "likely GI", "Hypokalemia": "supplement"}
