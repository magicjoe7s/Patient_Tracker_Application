"""Two-way SOAP sync: only edited sections apply, and structural changes can be undone."""

from __future__ import annotations

import pytest

from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.exceptions import InvalidOperationError
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.problem_service import ProblemService
from icu_patient_tracker.services.soap_service import SOAPService

PROBLEMS = "## Active Problem List\n- AKI\n- Hypoglycemia\n"
EXAM_PLACEHOLDER = "**Pertinent Exam Findings / POCUS**\n- #INPUT#"


class Chart:
    def __init__(self, database_manager: DatabaseManager) -> None:
        factory = database_manager.unit_of_work
        self.patients = PatientService(factory)
        self.problems = ProblemService(factory)
        self.soap = SOAPService(factory)
        patient = self.patients.create(name="Bella", species="Canine")
        self.patient_id = patient.id
        self.day_id = self.patients.get(patient.id).hospital_days[-1].id
        for title in ("AKI", "Hypoglycemia"):
            self.problems.add(self.patient_id, self.day_id, title=title)
        document = self.soap.create(self.patient_id, self.day_id, author="Clinician")
        self.document_id = document.id
        self.markdown = document.markdown_text
        assert PROBLEMS in self.markdown

    def save(self, markdown: str) -> None:
        self.markdown = markdown
        self.soap.save_markdown(self.patient_id, self.day_id, self.document_id, markdown)

    def titles(self) -> list[str]:
        return [
            problem.title
            for problem in self.problems.list(self.patient_id, self.day_id)
            if problem.status.value not in {"resolved", "inactive"}
        ]

    def stored_markdown(self) -> str:
        return self.soap.get(self.patient_id, self.day_id, self.document_id).markdown_text


@pytest.fixture
def chart(database_manager: DatabaseManager) -> Chart:
    return Chart(database_manager)


def test_untouched_stale_problem_section_does_not_overwrite_panel_edits(chart: Chart) -> None:
    # A problem added in the structured panel while the note was not refreshed.
    chart.problems.add(chart.patient_id, chart.day_id, title="Anemia")
    # The clinician only types in the exam section of the (stale) note.
    chart.save(
        chart.markdown.replace(EXAM_PLACEHOLDER, "**Pertinent Exam Findings / POCUS**\n- BAR")
    )
    assert chart.titles() == ["AKI", "Hypoglycemia", "Anemia"]
    assert chart.soap.last_sync_receipt() is None


def test_problem_added_in_note_is_reported_and_undo_restores_chart(chart: Chart) -> None:
    chart.save(chart.markdown.replace(PROBLEMS, PROBLEMS + "- Seizures\n"))
    assert chart.titles() == ["AKI", "Hypoglycemia", "Seizures"]
    receipt = chart.soap.last_sync_receipt()
    assert receipt is not None
    assert receipt.changes == ("Added problem: Seizures",)

    # Typing more free text after the sync does not block Undo or get reverted by it.
    chart.save(
        chart.markdown.replace(EXAM_PLACEHOLDER, "**Pertinent Exam Findings / POCUS**\n- BAR")
    )
    chart.soap.undo_sync(receipt.receipt_id)

    assert chart.titles() == ["AKI", "Hypoglycemia"]
    stored = chart.stored_markdown()
    assert "- Seizures" not in stored
    assert "- BAR" in stored
    assert chart.soap.last_sync_receipt() is None


def test_consecutive_autosaves_while_typing_merge_into_one_change(chart: Chart) -> None:
    chart.save(chart.markdown.replace(PROBLEMS, PROBLEMS + "- Sei\n"))
    chart.save(chart.markdown.replace("- Sei\n", "- Seizures\n"))
    receipt = chart.soap.last_sync_receipt()
    assert receipt is not None
    assert receipt.changes == ("Added problem: Seizures",)
    chart.soap.undo_sync(receipt.receipt_id)
    assert chart.titles() == ["AKI", "Hypoglycemia"]


def test_undo_is_refused_after_a_later_structural_change(chart: Chart) -> None:
    chart.save(chart.markdown.replace(PROBLEMS, PROBLEMS + "- Seizures\n"))
    receipt = chart.soap.last_sync_receipt()
    assert receipt is not None
    chart.problems.add(chart.patient_id, chart.day_id, title="Anemia")
    with pytest.raises(InvalidOperationError, match="changed after"):
        chart.soap.undo_sync(receipt.receipt_id)
    assert "Seizures" in chart.titles()


def test_free_text_only_edits_produce_no_receipt(chart: Chart) -> None:
    chart.save(
        chart.markdown.replace(EXAM_PLACEHOLDER, "**Pertinent Exam Findings / POCUS**\n- QAR")
    )
    assert chart.soap.last_sync_receipt() is None


def test_removed_problem_is_reported_and_restorable(chart: Chart) -> None:
    chart.save(chart.markdown.replace("- Hypoglycemia\n", ""))
    assert chart.titles() == ["AKI"]
    receipt = chart.soap.last_sync_receipt()
    assert receipt is not None
    assert receipt.changes == ("Removed problem: Hypoglycemia",)
    chart.soap.undo_sync(receipt.receipt_id)
    assert chart.titles() == ["AKI", "Hypoglycemia"]
    assert "- Hypoglycemia" in chart.stored_markdown()


def _status(chart: Chart, title: str) -> str:
    return next(
        problem.status.value
        for problem in chart.problems.list(chart.patient_id, chart.day_id)
        if problem.title == title
    )


def test_removing_a_problem_with_history_resolves_it_and_retyping_reactivates(
    chart: Chart,
) -> None:
    aki = next(
        problem
        for problem in chart.problems.list(chart.patient_id, chart.day_id)
        if problem.title == "AKI"
    )
    chart.problems.update_from(
        chart.patient_id, chart.day_id, aki.id, title="AKI", priority=aki.priority,
        plan="fluids 2x maintenance",
    )
    chart.markdown = chart.stored_markdown()
    chart.save(chart.markdown.replace("- AKI\n", ""))
    assert chart.titles() == ["Hypoglycemia"]
    assert _status(chart, "AKI") == "resolved"
    receipt = chart.soap.last_sync_receipt()
    assert receipt is not None and receipt.changes == ("Resolved problem: AKI",)

    chart.save(chart.markdown.replace("- Hypoglycemia\n", "- Hypoglycemia\n- AKI\n"))
    assert _status(chart, "AKI") == "active"
    revived = next(
        problem
        for problem in chart.problems.list(chart.patient_id, chart.day_id)
        if problem.title == "AKI"
    )
    assert revived.lineage_id == aki.lineage_id
    assert revived.plan == "fluids 2x maintenance"


def test_problem_added_in_panel_survives_a_stale_note_edit(chart: Chart) -> None:
    chart.problems.add(chart.patient_id, chart.day_id, title="Anemia")
    # The note was not refreshed, so it still shows only AKI and Hypoglycemia.
    chart.save(chart.markdown.replace(PROBLEMS, PROBLEMS + "- Seizures\n"))
    assert chart.titles() == ["AKI", "Hypoglycemia", "Seizures", "Anemia"]
    receipt = chart.soap.last_sync_receipt()
    assert receipt is not None
    assert receipt.changes == ("Added problem: Seizures",)
    assert receipt.conflicts == ("kept problem Anemia",)
    assert "also changed outside the note" in receipt.summary


def test_problem_removed_in_panel_is_not_brought_back_by_a_stale_note(chart: Chart) -> None:
    hypo = next(
        problem
        for problem in chart.problems.list(chart.patient_id, chart.day_id)
        if problem.title == "Hypoglycemia"
    )
    chart.problems.remove_from(chart.patient_id, chart.day_id, hypo.id)
    chart.save(chart.markdown.replace(PROBLEMS, PROBLEMS + "- Seizures\n"))
    assert chart.titles() == ["AKI", "Seizures"]
    receipt = chart.soap.last_sync_receipt()
    assert receipt is not None
    assert receipt.conflicts == ("kept Hypoglycemia removed",)
