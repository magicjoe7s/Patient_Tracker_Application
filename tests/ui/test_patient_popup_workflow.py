"""Shared-context Patient Popup handoff and navigation tests."""

from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, QRect, Qt
from PySide6.QtGui import QMouseEvent, QTextCursor
from PySide6.QtTest import QTest

from icu_patient_tracker.app.bootstrap import ApplicationRuntime, create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.domain.enums import CareMode, SOAPDocumentType
from tests.ui.wait import wait_for


def _runtime(tmp_path: Path) -> ApplicationRuntime:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
            autosave_debounce_seconds=0,
        )
    )
    return create_runtime(["icu-patient-tracker"], config_path)


def test_application_shortcut_targets_popup_and_preserves_draft(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        window = runtime.window
        patient = runtime.controller.create_patient(name="Bella", species="Canine")
        assert patient is not None
        assert runtime.controller.select_patient(patient.id)
        window._show_patient_popup("sandbox")
        popup = window._patient_popup
        assert popup is not None
        popup.sandbox_editor.setPlainText("Draft remains in popup")
        cursor = popup.sandbox_editor.textCursor()
        cursor.setPosition(3)
        popup.sandbox_editor.setTextCursor(cursor)
        popup.set_compact(True)

        window.toggle_application_visibility()
        runtime.application.processEvents()
        assert popup.isVisible() and not popup.is_compact
        assert not window.isVisible()
        assert popup.mode == "sandbox"
        assert popup.sandbox_editor.toPlainText() == "Draft remains in popup"
        assert popup.sandbox_editor.textCursor().position() == 3

        popup.activateWindow()
        runtime.application.processEvents()
        window.toggle_application_visibility()
        assert popup.is_compact
        window.toggle_application_visibility()
        assert not popup.is_compact

        popup.showMinimized()
        window.toggle_application_visibility()
        assert not popup.isMinimized()
        assert not window.isVisible()

        window.enable_tray_residency()
        window.hide_to_tray()
        assert not popup.isVisible()
        window.toggle_application_visibility()
        assert popup.isVisible()
        assert not window.isVisible()

        assert popup.return_to_main()
        assert not window._popup_in_use
        assert window.isVisible()
    finally:
        runtime.shutdown()


def test_popup_expansion_recovers_to_monitor_left_edge(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    try:
        runtime.window._show_patient_popup("sandbox")
        popup = runtime.window._patient_popup
        assert popup is not None
        # Negative coordinates also cover a monitor to the left of the primary screen.
        available = QRect(-1200, 40, 1000, 700)

        class Screen:
            def availableGeometry(self):
                return available

        monkeypatch.setattr(type(runtime.application), "screenAt", lambda _point: Screen())
        popup.resize(420, 480)
        expanded_size = popup.size()
        popup.set_compact(True)
        popup.move(available.right() - popup.width() + 1, available.bottom() - 60)
        popup.set_compact(False)
        assert popup.x() == available.left()
        assert available.contains(popup.frameGeometry())
        assert popup.size() == expanded_size

        popup.move(-1100, 80)
        popup.activate_editor()
        assert popup.pos().toTuple() == (-1100, 80)

        popup.move(4000, 4000)
        popup.activate_editor()
        assert popup.x() == available.left()
        assert available.contains(popup.frameGeometry())

        popup.resize(1200, 900)
        popup.activate_editor()
        assert available.contains(popup.frameGeometry())
    finally:
        runtime.shutdown()


def test_popup_handoff_saves_main_and_returns_popup_edits(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None,
            name="Bella",
            species="Canine",
        )
        main_editor = runtime.window.workspace.soap.markdown
        main_editor.setPlainText("Main handoff #INPUT#")
        runtime.window.show()

        runtime.window._show_patient_popup("soap")
        popup = runtime.window._patient_popup

        assert popup is not None and popup.isVisible()
        assert not runtime.window.isVisible()
        assert popup.soap_editor.toPlainText() == "Main handoff #INPUT#"
        popup.soap_editor.setPlainText("Popup canonical text")
        cursor = popup.soap_editor.textCursor()
        cursor.setPosition(3)
        cursor.setPosition(8, cursor.MoveMode.KeepAnchor)
        popup.soap_editor.setTextCursor(cursor)
        popup.set_mode("sandbox")
        popup.set_mode("soap")
        assert popup.soap_editor.textCursor().selectionStart() == 3
        assert popup.soap_editor.textCursor().selectionEnd() == 8

        assert popup.return_to_main()

        assert runtime.window.isVisible()
        assert not popup.isVisible()
        assert main_editor.toPlainText() == "Popup canonical text"
        day = runtime.controller.selected_day()
        assert day is not None
        assert day.soap_documents[-1].markdown_text == "Popup canonical text"
    finally:
        runtime.shutdown()


def test_popup_patient_navigation_flushes_and_restores_context_caret(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        patients = runtime.controller.services.patients
        first = patients.create(name="First", species="Canine")
        second = patients.create(name="Second", species="Feline")
        assert runtime.controller.select_patient(first.id)
        runtime.window._show_patient_popup("sandbox")
        popup = runtime.window._patient_popup
        assert popup is not None
        popup.sandbox_editor.setPlainText("first sandbox")
        cursor = popup.sandbox_editor.textCursor()
        cursor.setPosition(2)
        popup.sandbox_editor.setTextCursor(cursor)

        assert popup.select_relative_patient(1)
        assert runtime.controller.context.patient_id == second.id
        assert patients.get(first.id).hospital_days[-1].sandbox_text == "first sandbox"
        popup.sandbox_editor.setPlainText("second sandbox")
        cursor = popup.sandbox_editor.textCursor()
        cursor.setPosition(6)
        popup.sandbox_editor.setTextCursor(cursor)

        assert popup.select_relative_patient(-1)
        assert runtime.controller.context.patient_id == first.id
        assert popup.sandbox_editor.toPlainText() == "first sandbox"
        assert popup.sandbox_editor.textCursor().position() == 2
        assert patients.get(second.id).hospital_days[-1].sandbox_text == "second sandbox"
    finally:
        runtime.shutdown()


def test_popup_autosave_preserves_the_active_cursor_and_selection(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None,
            name="Bella",
            species="Canine",
        )
        runtime.window._show_patient_popup("soap")
        popup = runtime.window._patient_popup
        assert popup is not None
        draft = "Popup typing remains uninterrupted"
        popup.soap_editor.setPlainText(draft)
        popup.soap_editor.setFocus()
        cursor = popup.soap_editor.textCursor()
        cursor.setPosition(6)
        cursor.setPosition(12, QTextCursor.MoveMode.KeepAnchor)
        popup.soap_editor.setTextCursor(cursor)

        assert runtime.controller.flush_pending()
        runtime.application.processEvents()

        saved_cursor = popup.soap_editor.textCursor()
        assert popup.soap_editor.hasFocus()
        assert popup.soap_editor.toPlainText() == draft
        assert saved_cursor.selectionStart() == 6
        assert saved_cursor.selectionEnd() == 12
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("mode", ["soap", "sandbox", "problems"])
@pytest.mark.parametrize("force", [False, True])
def test_popup_background_refresh_preserves_live_caret_and_focus(
    tmp_path: Path, mode: str, force: bool
) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None, name="Cursor refresh", species="Canine"
        )
        runtime.window._show_patient_popup(mode)
        popup = runtime.window._patient_popup
        assert popup is not None
        editor = popup._current_editor()
        editor.setPlainText("First line\nSecond line\nThird line")
        assert runtime.controller.flush_pending()
        # Remember an older position, as when collapsing and reopening the popup.
        cursor = editor.textCursor()
        cursor.setPosition(1)
        editor.setTextCursor(cursor)
        popup.set_compact(True)
        popup.set_compact(False)
        cursor.setPosition(18)
        cursor.setPosition(12, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        popup.activateWindow()
        editor.setFocus()
        runtime.application.processEvents()
        text = editor.toPlainText()
        scroll = editor.verticalScrollBar().value()
        undo_available = editor.document().isUndoAvailable()

        popup.refresh(force=force)

        assert editor.textCursor().anchor() == 18
        assert editor.textCursor().position() == 12
        assert editor.toPlainText() == text
        assert editor.verticalScrollBar().value() == scroll
        assert editor.document().isUndoAvailable() == undo_available
        assert editor.hasFocus()
        # A refresh must not pull focus back from a control the user selected.
        popup.main_button.setFocus()
        popup.refresh(force=force)
        assert popup.main_button.hasFocus()
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("mode", ["soap", "sandbox", "problems"])
def test_popup_typing_resumes_at_live_caret_after_delayed_autosave(
    tmp_path: Path, mode: str
) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None, name="Delayed save", species="Canine"
        )
        runtime.window._show_patient_popup(mode)
        popup = runtime.window._patient_popup
        assert popup is not None
        editor = popup._current_editor()
        popup.activateWindow()
        editor.setFocus()
        runtime.application.processEvents()
        editor.setPlainText("Alpha omega")
        cursor = editor.textCursor()
        cursor.setPosition(6)
        editor.setTextCursor(cursor)
        QTest.keyClicks(editor, "middle ")
        assert wait_for(lambda: runtime.controller.context.save_status == "Saved")
        runtime.application.processEvents()

        assert editor.textCursor().position() == 13
        QTest.keyClicks(editor, "next ")
        assert editor.toPlainText() == "Alpha middle next omega"
        assert runtime.controller.flush_pending()
    finally:
        runtime.shutdown()


def test_popup_compact_pin_and_failed_save_safety(
    tmp_path: Path,
    monkeypatch,
) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None,
            name="Bella",
            species="Canine",
        )
        runtime.window.show()
        runtime.window._show_patient_popup("soap")
        popup = runtime.window._patient_popup
        assert popup is not None

        popup.set_compact(True)
        assert popup.is_compact
        assert popup.size().toTuple() == popup.COMPACT_SIZE
        assert not popup.editors.isVisible()
        assert not popup.main_button.isVisible()
        assert popup.compact_button.text() == "Full"

        start = popup.frameGeometry().topLeft()
        press_global = start + popup.patient_label.geometry().center()
        move_global = press_global + popup.patient_label.geometry().bottomRight()
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(4, 4),
            QPointF(press_global),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(20, 20),
            QPointF(move_global),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        assert popup.eventFilter(popup.patient_label, press)
        assert popup.eventFilter(popup.patient_label, move)
        assert popup.frameGeometry().topLeft() != start

        popup.set_compact(False)
        assert popup.editors.isVisible()
        popup.set_pinned(False)
        assert not popup.windowFlags() & Qt.WindowType.WindowStaysOnTopHint

        popup.soap_editor.setPlainText("must not be discarded")
        original_flush = runtime.controller.flush_pending
        monkeypatch.setattr(runtime.controller, "flush_pending", lambda: False)
        assert not popup.return_to_main()
        assert popup.isVisible()
        assert not runtime.window.isVisible()
        monkeypatch.setattr(runtime.controller, "flush_pending", original_flush)
    finally:
        runtime.shutdown()


def test_small_visible_workspace_hands_off_to_popup(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None,
            name="Bella",
            species="Canine",
        )
        runtime.window.show()
        runtime.window.workspace.tabs.setCurrentWidget(runtime.window.workspace.sandbox)
        runtime.window.resize(800, 550)
        runtime.application.processEvents()
        runtime.application.processEvents()

        popup = runtime.window._patient_popup
        assert popup is not None and popup.isVisible()
        assert not runtime.window.isVisible()
        assert popup.mode == "sandbox"
        assert popup.return_to_main()
    finally:
        runtime.shutdown()


def test_patient_popup_exposes_primary_save_new_and_find_shortcuts(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456",
            name="Bella",
            species="Canine",
        )
        runtime.window._show_patient_popup("sandbox")
        popup = runtime.window._patient_popup
        assert popup is not None
        sequences = {
            sequence.toString()
            for action in popup.actions()
            for sequence in action.shortcuts()
        }
        assert {"Ctrl+S", "Ctrl+N", "Ctrl+F"} <= sequences

        popup.sandbox_editor.setPlainText("Saved from popup shortcut")
        popup.save_requested.emit()
        assert popup.status_label.text() == "Saved"
        assert runtime.controller.selected_day().sandbox_text == "Saved from popup shortcut"
    finally:
        runtime.shutdown()


def test_popup_follows_sandbox_and_restores_custom_size(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None, name="Sandbox patient", species="Canine"
        )
        runtime.window.workspace.tabs.setCurrentWidget(runtime.window.workspace.sandbox)
        runtime.window.workspace.sandbox.editor.setPlainText("Sandbox handoff")
        runtime.window._toggle_patient_popup()
        popup = runtime.window._patient_popup
        assert popup is not None and popup.mode == "sandbox"
        assert popup.sandbox_editor.toPlainText() == "Sandbox handoff"
        assert popup.tabs.tabText(popup.tabs.currentIndex()) == "Sandbox"
        popup.resize(460, 530)
        expanded = popup.size()
        popup.set_compact(True)
        popup.set_compact(False)
        assert popup.size() == expanded
        popup.move_tab(1)
        assert popup.mode == "soap"
        popup.move_tab(-1)
        assert popup.mode == "sandbox"
    finally:
        runtime.shutdown()


def test_er_popup_switches_documents_and_blocks_failed_save(tmp_path: Path, monkeypatch) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn=None, name="ER patient", species="Canine", care_mode=CareMode.ER
        )
        runtime.window._show_patient_popup()
        popup = runtime.window._patient_popup
        assert popup is not None and popup.mode == "admission"
        assert [popup.tabs.tabText(i) for i in range(popup.tabs.count())] == [
            "APSO", "Problems", "Sandbox"
        ]
        popup.soap_editor.setPlainText("APSO draft")
        popup.set_mode("sandbox")
        popup.sandbox_editor.setPlainText("Sandbox draft")
        popup.set_mode("admission")
        assert popup.soap_editor.toPlainText() == "APSO draft"
        assert runtime.controller.selected_day().sandbox_text == "Sandbox draft"
        monkeypatch.setattr(runtime.controller, "flush_pending", lambda: False)
        popup.tabs.setCurrentIndex(2)
        assert popup.mode == "admission"
        assert popup.tabs.currentIndex() == 0
        assert popup.soap_editor.toPlainText() == "APSO draft"
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("minimize", [False, True])
@pytest.mark.parametrize(
    ("care_mode", "document_type"),
    [
        (CareMode.ICU, SOAPDocumentType.DAILY),
        (CareMode.ER, SOAPDocumentType.ADMISSION),
        (CareMode.HOSPITALIST, SOAPDocumentType.PROGRESS),
    ],
)
def test_popup_copy_to_emr_copies_note_from_any_tab(
    tmp_path: Path, care_mode: CareMode, document_type: SOAPDocumentType, minimize: bool
) -> None:
    runtime = _runtime(tmp_path)
    try:
        controller = runtime.controller
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        if care_mode is not CareMode.ICU:
            assert controller.change_patient_care_mode(care_mode) is not None
        controller.services.settings.update(minimize_after_copy=minimize)
        runtime.window._show_patient_popup()
        popup = runtime.window._patient_popup
        assert popup is not None and popup.copy_button.isEnabled()
        popup.soap_editor.appendPlainText("typed just before copying")
        popup.set_mode("sandbox")
        runtime.application.clipboard().clear()

        popup.copy_button.click()

        assert "typed just before copying" in runtime.application.clipboard().text()
        day = controller.selected_day()
        assert day is not None
        uploaded = [item.document_type for item in day.soap_documents if item.emr_uploaded]
        assert uploaded == [document_type]
        assert "copied and marked uploaded" in popup.status_label.text()
        assert popup.is_compact is minimize
    finally:
        runtime.shutdown()


def test_popup_mrn_click_and_shortcut_copy_only_the_mrn(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        controller = runtime.controller
        clipboard = runtime.application.clipboard()
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        patient_id = controller.context.patient_id
        assert patient_id is not None
        runtime.window._show_patient_popup("sandbox")
        popup = runtime.window._patient_popup
        assert popup is not None
        assert "MRN 123456" in popup.mrn_button.text()
        assert popup.mrn_button.focusPolicy() is Qt.FocusPolicy.NoFocus

        # Saves typed text first, stays open, and survives the resulting refreshes.
        popup.sandbox_editor.setPlainText("Pending note")
        popup.mrn_button.click()
        runtime.application.processEvents()
        assert clipboard.text() == "123456"
        assert controller.selected_day().sandbox_text == "Pending note"
        assert popup.isVisible() and not popup.is_compact and not runtime.window.isVisible()
        assert "copied" in popup.mrn_button.text()
        assert wait_for(lambda: "MRN 123456" in popup.mrn_button.text())

        popup.set_compact(True)
        assert popup.mrn_button.isHidden() and popup.patient_label.text() == "Bella"
        clipboard.clear()
        assert runtime.window._invoke_action("copy_mrn")
        assert clipboard.text() == "123456" and popup.is_compact
        assert popup.patient_label.text() == "MRN copied ✓"
        assert wait_for(lambda: popup.patient_label.text() == "Bella")
        popup.set_compact(False)

        # A correction shows at once, and confirmation never carries to another patient.
        assert controller.update_patient_mrn(patient_id, "654321") is not None
        runtime.application.processEvents()
        assert "MRN 654321" in popup.mrn_button.text()
        popup.mrn_button.click()
        assert clipboard.text() == "654321"
        other = controller.services.patients.create(name="Milo", species="Feline")
        assert controller.select_patient(other.id)
        assert popup.mrn_button.text() == "· No MRN" and not popup.mrn_button.isEnabled()
        assert not runtime.window._invoke_action("copy_mrn")
        assert clipboard.text() == "654321"
        assert popup.status_label.text() == "No MRN recorded"
    finally:
        runtime.shutdown()


def test_copy_mrn_action_works_from_main(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        runtime.window._invoke_action("copy_mrn")
        assert runtime.application.clipboard().text() == "123456"
    finally:
        runtime.shutdown()


def test_ctrl_alt_m_keypress_copies_mrn_while_typing_in_popup(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        runtime.window._show_patient_popup("sandbox")
        popup = runtime.window._patient_popup
        assert popup is not None
        popup.activateWindow()
        popup.sandbox_editor.setFocus()
        assert wait_for(lambda: popup.isActiveWindow())
        clipboard = runtime.application.clipboard()
        clipboard.setText("unchanged")

        QTest.keyClick(
            popup.sandbox_editor,
            Qt.Key.Key_M,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier,
        )

        assert clipboard.text() == "123456"
        assert popup.isVisible() and not popup.is_compact
    finally:
        runtime.shutdown()


def test_popup_copy_to_emr_stops_when_save_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _runtime(tmp_path)
    try:
        assert runtime.window.patient_panel.create_patient(
            mrn="123456", name="Bella", species="Canine"
        )
        runtime.window._show_patient_popup("soap")
        popup = runtime.window._patient_popup
        assert popup is not None
        runtime.application.clipboard().setText("unchanged")
        with monkeypatch.context() as patch:
            patch.setattr(runtime.controller, "flush_pending", lambda: False)
            assert not popup.copy_to_emr()
        assert runtime.application.clipboard().text() == "unchanged"
        day = runtime.controller.selected_day()
        assert day is not None and not any(item.emr_uploaded for item in day.soap_documents)
    finally:
        runtime.shutdown()


def test_global_mrn_hotkey_copies_while_popup_is_minimized(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        window = runtime.window
        patient = runtime.controller.create_patient(name="Bella", species="Canine", mrn="123456")
        assert patient is not None
        assert runtime.controller.select_patient(patient.id)
        window._show_patient_popup("sandbox")
        popup = window._patient_popup
        assert popup is not None
        popup.showMinimized()
        runtime.application.processEvents()
        runtime.application.clipboard().setText("something else")

        window.copy_mrn_from_hotkey()

        assert runtime.application.clipboard().text() == "123456"
        # Copying must not pop the minimized window back up over the EMR.
        assert popup.isMinimized()
    finally:
        runtime.shutdown()
