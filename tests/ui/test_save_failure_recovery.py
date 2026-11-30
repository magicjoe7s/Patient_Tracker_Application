"""Save errors remain dismissible and allow verified local-draft exit and recovery."""

from unittest.mock import Mock

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.services.exceptions import RecoveryServiceError
from tests.ui.test_panels import make_selected_runtime
from tests.ui.wait import wait_for


def fail_sandbox_save(runtime, monkeypatch):
    runtime.window.show()
    panel = runtime.window.workspace.sandbox
    runtime.window.workspace.tabs.setCurrentWidget(panel)
    panel.editor.setPlainText("Important unsaved draft")
    monkeypatch.setattr(runtime.controller, "save_sandbox", lambda _text: None)
    assert not runtime.controller.flush_pending()
    return panel


def test_keep_editing_is_nonmodal_and_retry_resumes_automatic_saving(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    original = runtime.controller.save_sandbox
    try:
        panel = fail_sandbox_save(runtime, monkeypatch)
        runtime.autosave._save_failed("Simulated autosave error")
        assert not runtime.autosave.is_active
        dialog = runtime.window._error_dialog
        assert dialog is not None
        assert QApplication.activeModalWidget() is None
        assert {b.text() for b in dialog.buttons()} >= {
            "Keep Editing",
            "Retry Save",
            "Save Draft && Exit",
        }
        dialog.button(QMessageBox.StandardButton.Ok).click()
        runtime.application.processEvents()
        assert runtime.window._error_dialog is None
        panel.editor.setPlainText("Corrected draft")
        monkeypatch.setattr(runtime.controller, "save_sandbox", original)
        runtime.window._show_error("Save pending edits", "Try saving again")
        dialog = runtime.window._error_dialog
        next(b for b in dialog.buttons() if b.text() == "Retry Save").click()
        assert wait_for(lambda: not runtime.controller.has_pending_editor("sandbox"))
        assert runtime.controller.selected_day().sandbox_text == "Corrected draft"
        assert runtime.autosave.is_active
        assert runtime.window._error_dialog is None
    finally:
        monkeypatch.setattr(runtime.controller, "save_sandbox", original)
        runtime.shutdown()


def test_manual_save_after_failure_also_restarts_the_autosave_timer(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    original = runtime.controller.save_sandbox
    try:
        fail_sandbox_save(runtime, monkeypatch)
        runtime.autosave._save_failed("Simulated autosave error")
        assert not runtime.autosave.is_active
        monkeypatch.setattr(runtime.controller, "save_sandbox", original)
        assert runtime.controller.flush_pending()
        assert runtime.autosave.is_active
    finally:
        monkeypatch.setattr(runtime.controller, "save_sandbox", original)
        runtime.shutdown()


def test_draft_exit_preserves_failed_text_and_recovers_on_next_launch(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    patient_id = runtime.controller.context.patient_id
    day_id = runtime.controller.context.hospital_day_id
    original = runtime.controller.save_sandbox
    try:
        fail_sandbox_save(runtime, monkeypatch)
        assert not runtime.window.close_for_exit()
        assert runtime.window.isVisible()
        final_sync = Mock(return_value=True)
        monkeypatch.setattr(runtime.sync, "sync_before_shutdown", final_sync)
        dialog = runtime.window._error_dialog
        next(b for b in dialog.buttons() if b.text() == "Save Draft && Exit").click()
        assert wait_for(lambda: runtime._is_shutdown)
        assert runtime.window.exiting_with_recovery
        assert not runtime.window.isVisible()
        final_sync.assert_not_called()
        snapshot = runtime.controller.services.recovery.available()
        assert snapshot.patient_id == patient_id and snapshot.hospital_day_id == day_id
        assert any(
            e.key == "sandbox" and e.values["markdown_text"] == "Important unsaved draft"
            for e in snapshot.entries
        )
    finally:
        monkeypatch.setattr(runtime.controller, "save_sandbox", original)
        runtime.shutdown()

    reopened = create_runtime(["tracker"], tmp_path / "config.json")
    try:
        reopened.window._recovery_offer_timer.stop()
        reopened.controller.select_patient(patient_id)
        assert reopened.controller.selected_day().sandbox_text == ""
        snapshot = reopened.controller.recovery_snapshot()
        assert reopened.window._select_recovery_context(snapshot)
        reopened.window._apply_recovery(snapshot)
        assert reopened.window.workspace.sandbox.editor.toPlainText() == "Important unsaved draft"
        assert reopened.controller.flush_pending()
        assert reopened.controller.selected_day().sandbox_text == "Important unsaved draft"
    finally:
        reopened.shutdown()


def test_failed_recovery_write_never_closes_or_discards_pending_text(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    original = runtime.controller.save_sandbox
    try:
        panel = fail_sandbox_save(runtime, monkeypatch)
        with monkeypatch.context() as patch:
            patch.setattr(
                runtime.controller.services.recovery,
                "flush",
                Mock(side_effect=RecoveryServiceError("Disk unavailable")),
            )
            runtime.window._save_draft_and_exit()
        assert not runtime._is_shutdown
        assert not runtime.window.exiting_with_recovery
        assert runtime.controller.has_pending_editor("sandbox")
        assert panel.editor.toPlainText() == "Important unsaved draft"
        assert runtime.window.isVisible()
    finally:
        monkeypatch.setattr(runtime.controller, "save_sandbox", original)
        runtime.shutdown()


def test_unprotected_pending_operation_cannot_be_discarded_by_draft_exit(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    try:
        runtime.controller.mark_editor_dirty("without-snapshot", lambda: None)
        assert not runtime.controller.prepare_recovery_exit()
        assert runtime.controller.has_pending_editor("without-snapshot")
    finally:
        runtime.shutdown()


def test_save_error_can_be_dismissed_with_window_close_or_escape(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    try:
        runtime.window._show_error("Save pending edits", "Synthetic save failure")
        dialog = runtime.window._error_dialog
        assert dialog.close()
        assert runtime.window._error_dialog is None
        runtime.window._show_error("Save pending edits", "Synthetic save failure")
        QTest.keyClick(runtime.window._error_dialog, Qt.Key.Key_Escape)
        runtime.application.processEvents()
        assert runtime.window._error_dialog is None
    finally:
        runtime.shutdown()
