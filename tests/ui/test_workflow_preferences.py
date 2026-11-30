"""Problem draft editing, empty hourly digest, and window restore regressions."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QTextCursor
from PySide6.QtTest import QTest

from icu_patient_tracker.dialogs.reminder_digest_dialog import ReminderDigestDialog
from icu_patient_tracker.dialogs.settings_dialog import SettingsDialog
from icu_patient_tracker.services.reminder_service import HourlyDigest
from icu_patient_tracker.ui.reminder_adapter import QtReminderAdapter
from icu_patient_tracker.ui.theme_manager import Theme, ThemeManager
from tests.ui.test_panels import make_selected_runtime
from tests.ui.test_reminder_adapter import FakeReminderService, FakeSink
from tests.ui.wait import wait_for


def test_freeform_problem_draft_is_shared_saved_and_reordered(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.show()
        panel = window.workspace.problems
        window.workspace.tabs.setCurrentWidget(panel)
        panel.editor.setFocus()
        runtime.application.processEvents()
        panel.editor.setPlainText("• Anemia\n   • PCV 22%\n• Hypotension")
        assert window.workspace.patient_summary.running_problems.toPlainText() == (
            panel.editor.toPlainText()
        )
        cursor = panel.editor.textCursor()
        cursor.setPosition(10)
        cursor.setPosition(13, QTextCursor.MoveMode.KeepAnchor)
        panel.editor.setTextCursor(cursor)
        assert runtime.controller.flush_pending()
        assert panel.editor.textCursor().selectedText() == cursor.selectedText()
        problems = runtime.controller.problems()
        assert [(problem.title, problem.description) for problem in problems] == [
            ("Anemia", "PCV 22%"), ("Hypotension", "")
        ]
        panel.refresh()
        panel.list_view.setCurrentIndex(panel.model.index_for(problems[1].id))
        panel._move(-1)
        assert [p.id for p in runtime.controller.problems()] == [problems[1].id, problems[0].id]
        assert panel.editor.toPlainText().startswith("• Hypotension")

        panel.editor.setFocus()
        runtime.application.processEvents()
        QTest.keyClick(panel.editor, Qt.Key.Key_A, Qt.KeyboardModifier.AltModifier)
        assert panel.editor.toPlainText().endswith("\n• ")
        # An empty quick-add line must not become a problem during autosave.
        assert runtime.controller.flush_pending()
        assert len(runtime.controller.problems()) == 2
        QTest.keyClicks(panel.editor, "Sepsis")
        assert runtime.controller.flush_pending()
        assert runtime.controller.problems()[-1].title == "Sepsis"
    finally:
        runtime.shutdown()


def test_empty_digest_does_not_pop_up_and_dialog_closes_after_three_seconds() -> None:
    from PySide6.QtWidgets import QApplication

    application = QApplication.instance() or QApplication([])
    clock = [datetime(2026, 10, 15, 10, tzinfo=UTC)]
    digest = HourlyDigest(clock[0], (), (), (), (), 0, 0)
    adapter = QtReminderAdapter(
        FakeReminderService((), digest), notification_sink=FakeSink(), now=lambda: clock[0]
    )
    received = []
    adapter.digest_ready.connect(received.append)
    adapter.poll()
    adapter.poll()
    assert received == []
    clock[0] += timedelta(hours=1)
    adapter.poll()
    assert received == []
    dialog = ReminderDigestDialog(digest)
    closed = []
    dialog.finished.connect(closed.append)
    dialog.show()
    application.processEvents()
    assert "No tasks" in dialog.summary.text()
    assert not dialog.snooze_button.isEnabled()
    assert dialog._empty_close_timer.interval() == 3000
    assert not closed
    QTest.qWait(3300)
    assert closed


def test_visibility_toggle_retains_geometry_and_maximized_state(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        window = runtime.window
        window.showNormal()
        window.setGeometry(45, 55, 1050, 730)
        window.activateWindow()
        runtime.application.processEvents()
        before = window.geometry()
        window.toggle_application_visibility()
        assert window.isMinimized()
        QTest.qWait(30)
        window.toggle_application_visibility()
        runtime.application.processEvents()
        assert window.geometry() == before
        window.showMaximized()
        window.activateWindow()
        runtime.application.processEvents()
        window.toggle_application_visibility()
        assert window.isMinimized()
        QTest.qWait(30)
        window.toggle_application_visibility()
        runtime.application.processEvents()
        assert window.isMaximized()
        window.showNormal()
        assert wait_for(lambda: window.geometry() == before)
    finally:
        runtime.shutdown()


def test_windows95_setting_persists_and_switches_back_to_modern_themes(tmp_path: Path) -> None:
    runtime = make_selected_runtime(tmp_path)
    try:
        dialog = SettingsDialog(runtime.controller)
        dialog.theme.setCurrentIndex(dialog.theme.findData("windows95"))
        dialog._save()
        assert runtime.controller.settings().theme == "windows95"
        manager = ThemeManager()
        assert manager.apply(runtime.application, "windows95") is Theme.WINDOWS_95
        assert "#008080" in runtime.application.styleSheet()
        reopened = SettingsDialog(runtime.controller)
        assert reopened.theme.currentText() == "Windows 95"
        reopened.close()
        for theme in (Theme.LIGHT, Theme.DARK):
            assert manager.apply(runtime.application, theme.value) is theme
            assert "MS Sans Serif" not in runtime.application.styleSheet()
    finally:
        runtime.shutdown()
