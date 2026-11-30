"""Headless Slice 9 Sandbox editor tests."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.domain.enums import TaskCategory, TaskStatus
from tests.ui.test_panels import make_selected_runtime
from tests.ui.wait import wait_for


def test_sandbox_tab_saves_exact_text_and_syncs_checkboxes(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        assert runtime.window.patient_panel.create_patient(mrn=None, name="Bella", species="Canine")
        panel = runtime.window.workspace.sandbox
        text = "## Ideas\n- [ ] CBC | urgent\n#INPUT#\n"
        panel.editor.setPlainText(text)

        assert panel.save()
        assert runtime.controller.preview_sandbox_tasks() is not None
        tasks = runtime.controller.tasks()
        assert [task.title for task in tasks] == ["CBC"]
        assert panel.editor.toPlainText() == text

        assert runtime.controller.flush_pending()
        assert runtime.controller.toggle_task(tasks[0])
        runtime.application.processEvents()
        assert panel.editor.toPlainText() == text.replace("- [ ] CBC", "- [x] CBC")
        assert runtime.controller.toggle_task(runtime.controller.tasks()[0])
        runtime.application.processEvents()
        assert panel.editor.toPlainText() == text

        cursor = panel.editor.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        panel.editor.setTextCursor(cursor)
        assert panel._move_input(False)
        assert panel.editor.textCursor().selectedText() == "#INPUT#"
    finally:
        runtime.shutdown()


def test_autosave_board_checks_and_popup_checks_sync_both_directions(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.show()
        panel = window.workspace.sandbox
        window.workspace.tabs.setCurrentWidget(panel)
        panel.editor.setFocus()
        runtime.application.processEvents()
        draft = "Keep my notes.\n- [ ] Recheck PCV\n"
        panel.editor.setPlainText(draft)
        cursor = panel.editor.textCursor()
        cursor.setPosition(5)
        panel.editor.setTextCursor(cursor)
        assert wait_for(lambda: not runtime.controller.has_pending_editor("sandbox"))
        assert panel.editor.toPlainText() == draft
        assert panel.editor.textCursor().position() == 5
        task = runtime.controller.tasks()[0]

        window._show_task_board()
        assert wait_for(lambda: window._task_board_dialog._loaded)
        pane = window._task_board_dialog.panes[TaskCategory.CLINICAL]
        pane.hide_completed.setChecked(False)
        for check, status, text in (
            (Qt.CheckState.Checked, TaskStatus.COMPLETED, draft.replace("[ ]", "[x]")),
            (Qt.CheckState.Unchecked, TaskStatus.PENDING, draft),
        ):
            assert pane.model.setData(
                pane.model.index_for(task.id), check, Qt.ItemDataRole.CheckStateRole
            )
            assert wait_for(lambda status=status: runtime.controller.tasks()[0].status is status)
            assert panel.editor.toPlainText() == text

        window._show_patient_popup("sandbox")
        popup = window._patient_popup
        popup.sandbox_editor.setPlainText(draft.replace("[ ]", "[x]"))
        assert runtime.controller.flush_pending()
        assert runtime.controller.tasks()[0].status is TaskStatus.COMPLETED
        assert runtime.controller.toggle_task(runtime.controller.tasks()[0])
        runtime.application.processEvents()
        assert popup.sandbox_editor.toPlainText() == draft
        assert len(runtime.controller.tasks()) == 1
    finally:
        runtime.shutdown()
