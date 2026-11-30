"""Alt+A routes to the selected patient's shared problem draft from every workspace."""

from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog

from tests.ui.test_panels import make_selected_runtime


def press_add(runtime, window):
    window.activateWindow()
    runtime.application.processEvents()
    QTest.keySequence(window.focusWidget() or window, QKeySequence("Alt+A"))
    runtime.application.processEvents()


def test_alt_a_from_every_main_tab_and_rounds(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.show()
        selected = runtime.controller.context.patient_id
        editor = window.workspace.problems.editor
        for index in range(window.workspace.tabs.count()):
            window.workspace.tabs.setCurrentIndex(index)
            before = editor.toPlainText()
            press_add(runtime, window)
            assert window.workspace.tabs.currentWidget() is window.workspace.problems
            assert editor.hasFocus()
            assert editor.toPlainText() == before + ("\n• " if before.strip() else "• ")
            editor.insertPlainText(f"Problem from tab {index}")
            assert runtime.controller.flush_pending()
            assert runtime.controller.context.patient_id == selected
        window._central_stack.setCurrentWidget(window.rounds_workspace)
        press_add(runtime, window)
        assert window._central_stack.currentWidget() is window._splitter
        assert editor.hasFocus()
        assert editor.toPlainText().endswith("\n• ")
    finally:
        runtime.shutdown()


def test_alt_a_from_popup_saves_outgoing_draft_and_targets_selected_patient(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        selected = controller.context.patient_id
        other = controller.services.patients.create(name="Other", species="Feline")
        runtime.window._show_patient_popup("sandbox")
        popup = runtime.window._patient_popup
        popup.sandbox_editor.setPlainText("Outgoing sandbox draft")
        press_add(runtime, popup)
        assert popup.mode == "problems" and popup.isVisible()
        assert not runtime.window.isVisible()
        assert popup.problems.editor.hasFocus()
        assert popup.problems.editor.toPlainText() == "• "
        popup.problems.editor.insertPlainText("New selected patient problem")
        assert controller.flush_pending()
        assert controller.context.patient_id == selected
        assert controller.selected_day().sandbox_text == "Outgoing sandbox draft"
        assert [p.title for p in controller.problems()] == ["New selected patient problem"]
        assert (
            controller.services.patients.get(other.id).hospital_days[0].problem_list.problems == ()
        )
        # A second press inside Problems must produce exactly one new entry.
        press_add(runtime, popup)
        assert popup.problems.editor.toPlainText().endswith("problem\n• ")
    finally:
        runtime.shutdown()


def test_alt_a_from_independent_task_board_with_main_hidden(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.hide()
        window._show_task_board()
        board = window._task_board_dialog
        press_add(runtime, board)
        assert window.isVisible()
        assert window.workspace.tabs.currentWidget() is window.workspace.problems
        assert window.workspace.problems.editor.toPlainText() == "• "
        assert window.workspace.problems.editor.hasFocus()
    finally:
        runtime.shutdown()


def test_alt_a_respects_modal_dialog_and_failed_save(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.show()
        window.workspace.tabs.setCurrentWidget(window.workspace.sandbox)
        dialog = QDialog(window)
        dialog.setWindowModality(Qt.WindowModality.ApplicationModal)
        dialog.show()
        press_add(runtime, dialog)
        assert window.workspace.problems.editor.toPlainText() == ""
        assert window.workspace.tabs.currentWidget() is window.workspace.sandbox
        dialog.close()
        monkeypatch.setattr(runtime.controller, "flush_pending", lambda: False)
        press_add(runtime, window)
        assert window.workspace.problems.editor.toPlainText() == ""
        assert window.workspace.tabs.currentWidget() is window.workspace.sandbox
    finally:
        monkeypatch.undo()
        runtime.shutdown()
