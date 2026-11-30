"""Actual key delivery from the popup uses the main action registry."""

from datetime import timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QInputDialog

from icu_patient_tracker.dialogs.task_editor_dialog import TaskEditorDialog
from icu_patient_tracker.domain.enums import CareMode, TaskCategory
from tests.ui.test_patient_popup_workflow import _runtime


def _open(runtime, mode=CareMode.ICU):
    assert runtime.window.patient_panel.create_patient(
        mrn=None, name="Shortcut patient", species="Canine", care_mode=mode
    )
    runtime.window._show_patient_popup("sandbox")
    popup = runtime.window._patient_popup
    assert popup is not None
    popup.activateWindow()
    popup.sandbox_editor.setFocus()
    runtime.application.processEvents()
    return popup


def _key(runtime, popup, sequence):
    QTest.keySequence(popup.focusWidget() or popup, QKeySequence(sequence))
    runtime.application.processEvents()


def test_every_registered_shortcut_dispatches_from_popup(tmp_path: Path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        popup = _open(runtime)
        assert not runtime.window.isVisible()
        assert set(runtime.window._actions.values()) <= set(popup.actions())
        received = []
        monkeypatch.setattr(runtime.window, "_invoke_action", lambda name: received.append(name))
        for definition in runtime.window._registry.definitions:
            for sequence in definition.shortcuts:
                received.clear()
                _key(runtime, popup, sequence)
                assert received == [definition.name], sequence
        popup.sandbox_editor.setPlainText("Native copy")
        popup.sandbox_editor.selectAll()
        _key(runtime, popup, "Ctrl+C")
        assert runtime.application.clipboard().text() == "Native copy"
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("mode", list(CareMode))
def test_new_day_aliases_save_draft_and_keep_popup_context(tmp_path: Path, monkeypatch, mode):
    runtime = _runtime(tmp_path)
    try:
        popup = _open(runtime, mode)
        first = runtime.controller.selected_day()
        popup.sandbox_editor.setPlainText("Outgoing day draft")
        prompted = []

        def answer(parent, *_args, **_kwargs):
            prompted.append(parent)
            assert parent is popup
            assert runtime.controller.selected_day().sandbox_text == "Outgoing day draft"
            return (first.calendar_date + timedelta(days=1)).isoformat(), True

        monkeypatch.setattr(QInputDialog, "getText", answer)
        _key(runtime, popup, "Ctrl+Shift+D")
        assert prompted == [popup]
        assert runtime.controller.selected_day().id != first.id
        assert runtime.controller.selected_day().day_number == 2
        assert popup.mode == "sandbox" and popup.isVisible()
        assert not runtime.window.isVisible()
        second_id = runtime.controller.context.hospital_day_id
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **kw: ("", False))
        _key(runtime, popup, "Alt+N")
        assert runtime.controller.context.hospital_day_id == second_id
        _key(runtime, popup, "Ctrl+Shift+I")
        assert runtime.controller.context.hospital_day_id == first.id
        assert popup.sandbox_editor.toPlainText() == "Outgoing day draft"
        _key(runtime, popup, "Ctrl+Shift+K")
        assert runtime.controller.context.hospital_day_id == second_id
    finally:
        runtime.shutdown()


def test_popup_focus_tabs_and_pin_shortcuts(tmp_path: Path):
    runtime = _runtime(tmp_path)
    try:
        popup = _open(runtime)
        _key(runtime, popup, "Alt+P")
        assert popup.mode == "problems" and popup.isVisible()
        _key(runtime, popup, "Alt+A")
        assert popup.problems.editor.toPlainText().endswith("• ")
        _key(runtime, popup, "Ctrl+3")
        assert popup.mode == "sandbox"
        _key(runtime, popup, "Ctrl+4")
        assert popup.mode == "problems"
        pinned = popup.is_pinned
        _key(runtime, popup, "Ctrl+Alt+P")
        assert popup.is_pinned is not pinned
        popup.activateWindow()
        runtime.application.processEvents()
        _key(runtime, popup, "Alt+E")
        assert not popup.isVisible() and runtime.window.isVisible()
        assert runtime.window.workspace.tabs.currentWidget() is runtime.window.workspace.charting
        assert runtime.window.workspace.charting.examination.hasFocus()
    finally:
        runtime.shutdown()


def test_failed_save_blocks_new_day_and_workspace_handoff(tmp_path: Path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        popup = _open(runtime)
        with monkeypatch.context() as patch:
            patch.setattr(runtime.controller, "flush_pending", lambda: False)
            patch.setattr(
                QInputDialog, "getText", lambda *a, **kw: pytest.fail("Unexpected dialog")
            )
            _key(runtime, popup, "Ctrl+Shift+D")
            _key(runtime, popup, "Ctrl+6")
            assert popup.isVisible() and not runtime.window.isVisible()
    finally:
        runtime.shutdown()


def test_popup_shortcuts_do_not_fire_through_modal_dialog(tmp_path: Path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        popup = _open(runtime)
        received = []
        monkeypatch.setattr(runtime.window, "_invoke_action", lambda name: received.append(name))
        dialog = QDialog(popup)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.show()
        dialog.activateWindow()
        runtime.application.processEvents()
        QTest.keySequence(dialog, QKeySequence("Ctrl+Shift+D"))
        runtime.application.processEvents()
        assert received == []
        dialog.close()
        popup.activateWindow()
        popup.sandbox_editor.setFocus()
        runtime.application.processEvents()
        _key(runtime, popup, "Ctrl+Shift+D")
        assert received == ["new_day"]
    finally:
        runtime.shutdown()


def test_task_and_rename_dialogs_open_above_popup(tmp_path: Path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        popup = _open(runtime)
        opened = []

        def cancel_task(dialog):
            opened.append((dialog.parentWidget(), dialog.values().category))
            return QDialog.DialogCode.Rejected

        monkeypatch.setattr(TaskEditorDialog, "exec", cancel_task)
        _key(runtime, popup, "Ctrl+T")
        _key(runtime, popup, "Ctrl+D")
        assert opened == [(popup, TaskCategory.CLINICAL), (popup, TaskCategory.DIAGNOSTIC)]
        rename_parents = []

        def rename(parent, *_args, **_kwargs):
            rename_parents.append(parent)
            return "Renamed in popup", True

        monkeypatch.setattr(QInputDialog, "getText", rename)
        _key(runtime, popup, "F2")
        assert rename_parents == [popup]
        assert runtime.controller.selected_patient().name == "Renamed in popup"
        assert popup.isVisible() and not runtime.window.isVisible()
    finally:
        runtime.shutdown()
