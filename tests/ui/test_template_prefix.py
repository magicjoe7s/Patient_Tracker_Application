"""Template headings remain in the output and never occupy a numbered choice."""

import pytest
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QApplication, QPlainTextEdit

from icu_patient_tracker.widgets.soap_panel import move_template_placeholder
from tests.ui.test_panels import make_selected_runtime


@pytest.mark.parametrize("choice", ["NE", "#INPUT#"])
def test_diagnostics_heading_is_prefix(monkeypatch, choice):
    application = QApplication.instance() or QApplication([])
    editor = QPlainTextEdit()
    editor.setPlainText("Before\n#INPUT#[### ICU Diagnostics:/NE /#INPUT#]\nAfter")
    offered = []

    def choose(choices, _parent=None):
        offered.append(choices)
        return choice

    monkeypatch.setattr("icu_patient_tracker.widgets.soap_panel.choose_template_option", choose)
    assert move_template_placeholder(editor, False)
    assert offered == [("NE", "#INPUT#")]
    assert editor.toPlainText() == f"Before\n### ICU Diagnostics: {choice}\nAfter"
    if choice == "#INPUT#":
        assert move_template_placeholder(editor, False)
        assert editor.textCursor().selectedText() == "#INPUT#"
        editor.insertPlainText("CBC pending")
        assert "### ICU Diagnostics: CBC pending" in editor.toPlainText()
    editor.deleteLater()
    application.processEvents()


def test_blank_prefix_and_backward_navigation(monkeypatch):
    application = QApplication.instance() or QApplication([])
    editor = QPlainTextEdit()
    editor.setPlainText("**Code Status:** #INPUT#[ /CPR /DNR]")
    editor.moveCursor(QTextCursor.MoveOperation.End)
    offered = []

    def choose(choices, _parent=None):
        offered.append(choices)
        return "DNR"

    monkeypatch.setattr("icu_patient_tracker.widgets.soap_panel.choose_template_option", choose)
    assert move_template_placeholder(editor, True)
    assert offered == [("CPR", "DNR")]
    assert editor.toPlainText() == "**Code Status:** DNR"
    editor.deleteLater()
    application.processEvents()


def test_resolved_diagnostics_prefix_survives_save_and_reload(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    try:
        panel = runtime.window.workspace.soap
        editor = panel.markdown
        text = editor.toPlainText()
        cursor = editor.textCursor()
        cursor.setPosition(text.index("#INPUT#[### ICU Diagnostics:"))
        editor.setTextCursor(cursor)
        monkeypatch.setattr(
            "icu_patient_tracker.widgets.soap_panel.choose_template_option",
            lambda choices, _parent=None: "NE",
        )
        assert move_template_placeholder(editor, False)
        assert runtime.controller.flush_pending()
        panel.refresh(force=True)
        assert "### ICU Diagnostics: NE" in editor.toPlainText()
        day = runtime.controller.selected_day()
        assert day is not None
        assert "### ICU Diagnostics: NE" in day.soap_documents[-1].markdown_text
    finally:
        runtime.shutdown()
