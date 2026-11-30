"""Note syncs stay silent unless they collide with chart edits, and can be undone."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from tests.ui.test_panels import make_selected_runtime


def test_routine_note_change_is_silent_and_undo_command_reverts_it(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        assert controller.add_problem("AKI") is not None
        document = controller.save_soap(None, markdown_text="")
        assert document is not None
        markdown = controller.services.soap.get(
            document.patient_id, document.hospital_day_id, document.id
        ).markdown_text
        assert "- AKI\n" in markdown

        saved = controller.save_soap(
            document.id, markdown_text=markdown.replace("- AKI\n", "- AKI\n- Seizures\n")
        )
        assert saved is not None
        runtime.application.processEvents()

        runtime.window._show_patient_popup("soap")
        popup = runtime.window._patient_popup
        assert popup is not None
        for notice in (runtime.window.workspace.sync_notice, popup.sync_notice):
            assert notice.receipt is None
            assert notice.isHidden()
        assert [problem.title for problem in controller.problems()] == ["AKI", "Seizures"]

        assert runtime.window._invoke_action("undo_note_sync")
        runtime.application.processEvents()
        assert [problem.title for problem in controller.problems()] == ["AKI"]
        assert not controller.undo_last_soap_sync()
    finally:
        runtime.shutdown()


def test_conflict_notice_hides_when_switching_to_another_patient(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        assert controller.add_problem("AKI") is not None
        document = controller.save_soap(None, markdown_text="")
        assert document is not None
        markdown = controller.services.soap.get(
            document.patient_id, document.hospital_day_id, document.id
        ).markdown_text
        controller.save_soap(document.id, markdown_text=markdown.replace("- AKI\n", ""))
        runtime.application.processEvents()
        notice = runtime.window.workspace.sync_notice
        assert notice.isHidden()
        receipt = controller.services.soap.last_sync_receipt()
        assert receipt is not None
        controller.soap_sync_applied.emit(replace(receipt, conflicts=("kept problem CKD",)))
        assert not notice.isHidden()
        assert "kept problem CKD" in notice.message.text()
        assert "Removed problem: AKI" in notice.message.text()
        other = controller.services.patients.create(name="Milo", species="Feline")
        assert controller.select_patient(other.id)
        runtime.application.processEvents()
        assert notice.isHidden()
    finally:
        runtime.shutdown()
