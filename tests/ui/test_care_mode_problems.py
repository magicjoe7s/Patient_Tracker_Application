"""Problem editing across popup, notes, care modes, and persisted charts."""

from datetime import timedelta
from pathlib import Path

import pytest

from icu_patient_tracker.dialogs.new_patient_dialog import NewPatientDialog
from icu_patient_tracker.domain.enums import CareMode, SOAPDocumentType
from tests.ui.test_patient_popup_workflow import _runtime


@pytest.mark.parametrize("mode", list(CareMode))
def test_popup_problem_edits_round_trip_through_notes(tmp_path: Path, mode: CareMode) -> None:
    runtime = _runtime(tmp_path)
    try:
        window = runtime.window
        assert window.patient_panel.create_patient(
            mrn=None, name="Bella", species="Canine", care_mode=mode
        )
        workspace = window.workspace
        if mode is CareMode.HOSPITALIST:
            workspace.tabs.setCurrentWidget(workspace.er_progress)
        workspace.tabs.setCurrentWidget(workspace.problems)
        window._show_patient_popup()
        popup = window._patient_popup
        assert popup is not None and popup.mode == "problems"
        popup.problems.editor.setPlainText("• Shock\n   • Hypovolemic")
        assert workspace.problems.editor.toPlainText() == popup.problems.editor.toPlainText()
        assert runtime.controller.flush_pending()
        popup.set_mode("soap")
        assert "Shock" in popup.soap_editor.toPlainText()
        popup.soap_editor.setPlainText(popup.soap_editor.toPlainText().replace("Shock", "Anemia"))
        assert runtime.controller.flush_pending()
        popup.set_mode("problems")
        assert "Anemia" in popup.problems.editor.toPlainText()
        assert "Shock" not in popup.problems.editor.toPlainText()
        popup.problems.editor.setPlainText("• Sepsis")
        assert runtime.controller.flush_pending()
        popup.set_mode("soap")
        assert "Sepsis" in popup.soap_editor.toPlainText()
        assert popup.return_to_main()
        assert runtime.controller.selected_patient().care_mode is mode
        expected = {
            CareMode.ICU: SOAPDocumentType.DAILY,
            CareMode.ER: SOAPDocumentType.ADMISSION,
            CareMode.HOSPITALIST: SOAPDocumentType.PROGRESS,
        }[mode]
        assert any(
            d.document_type is expected
            for d in runtime.controller.selected_day().soap_documents
        )
    finally:
        runtime.shutdown()


def test_hospitalist_option_persists_and_carries_problems(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        dialog = NewPatientDialog(initial_care_mode=CareMode.HOSPITALIST)
        assert [dialog.care_mode.itemText(i) for i in range(dialog.care_mode.count())] == [
            "ICU", "ER", "Hospitalist"
        ]
        assert dialog.values().care_mode is CareMode.HOSPITALIST
        dialog.deleteLater()
        assert runtime.window.patient_panel.create_patient(
            mrn=None, name="Bella", species="Canine", care_mode=CareMode.HOSPITALIST
        )
        patient_id = runtime.controller.selected_patient().id
        day = runtime.controller.selected_day()
        runtime.controller.add_problem("Anemia")
        next_day = runtime.controller.create_day(day.start_at + timedelta(days=1))
        assert next_day is not None
        assert [p.title for p in next_day.problem_list.active_problems] == ["Anemia"]
        patient = runtime.controller.services.patients.get(patient_id)
        assert patient.care_mode is CareMode.HOSPITALIST
    finally:
        runtime.shutdown()
