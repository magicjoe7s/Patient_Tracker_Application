"""Patient identity, shared diagnostics, and keyboard input-marker workflows."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QInputDialog

from tests.ui.test_panels import make_selected_runtime


def test_chart_editing_and_input_navigation(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    try:
        workspace = runtime.window.workspace
        runtime.window.show()
        workspace.tabs.setCurrentWidget(workspace.charting)
        runtime.application.processEvents()
        chart = workspace.charting
        chart.treatment.setPlainText("µg/kg/min #INPUT#")
        chart.examination.setPlainText("Exam #INPUT#")
        chart.treatment.setFocus()
        cursor = chart.treatment.textCursor()
        cursor.setPosition(0)
        chart.treatment.setTextCursor(cursor)
        QTest.keyClick(chart.treatment, Qt.Key.Key_Tab)
        assert chart.treatment.textCursor().selectedText() == "#INPUT#"
        QTest.keyClick(chart.treatment, Qt.Key.Key_Tab)
        assert chart.examination.textCursor().selectedText() == "#INPUT#"
        QTest.keyClick(chart.examination, Qt.Key.Key_Backtab)
        assert chart.treatment.textCursor().selectedText() == "#INPUT#"

        chart.diagnostic_summary.setPlainText("CBC: mild anemia")
        assert chart.diagnostics.toPlainText() == "CBC: mild anemia"
        assert runtime.controller.flush_pending()
        assert "µg/kg/min" in runtime.controller.selected_day().treatment_changes
        chart.diagnostics.setPlainText("CBC: moderate anemia")
        assert chart.diagnostic_summary.toPlainText() == "CBC: moderate anemia"
        assert runtime.controller.flush_pending()
        chart.refresh()
        assert "moderate anemia" in chart.diagnostic_summary.toPlainText()

        workspace.tabs.setCurrentWidget(workspace.sandbox)
        workspace.sandbox.editor.setPlainText("µg/kg/min #INPUT# and #INPUT#")
        workspace.sandbox.editor.setFocus()
        QTest.keyClick(workspace.sandbox.editor, Qt.Key.Key_Tab)
        assert workspace.sandbox.editor.textCursor().selectedText() == "#INPUT#"
        QTest.keyClick(workspace.sandbox.editor, Qt.Key.Key_Backtab)
        assert workspace.sandbox.editor.textCursor().selectedText() == "#INPUT#"

        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("NEW-MRN", True))
        workspace.patient_summary._edit_mrn()
        assert runtime.controller.selected_patient().mrn == "NEW-MRN"
    finally:
        runtime.shutdown()
