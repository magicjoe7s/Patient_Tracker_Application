"""Fast board notes require only text and Enter, with an explicit patient target."""

from datetime import timedelta

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QInputDialog

from icu_patient_tracker.domain.enums import ClinicalPriority, TaskCategory
from tests.ui.test_task_board_workflow import _runtime
from tests.ui.wait import wait_for


def test_housekeeping_enter_adds_once_and_stays_ready_for_next_note(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(
            name="Bella", species="Canine", mrn="123456"
        )
        runtime.controller.select_patient(patient.id)
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        board.activateWindow()
        runtime.application.processEvents()
        pane = board.panes[TaskCategory.HOUSEKEEPING]
        assert pane.quick_entry.hasFocus()
        assert "Bella" in board.quick_patient_label.text()
        assert "123456" in board.quick_patient_label.text()
        for text in ("Update treatment sheet", "Call owner after rounds"):
            pane.quick_entry.setText(text)
            QTest.keyClick(pane.quick_entry, Qt.Key.Key_Return)
            runtime.application.processEvents()
            assert pane.quick_entry.text() == ""
            assert pane.quick_entry.hasFocus()
            assert QApplication.activeModalWidget() is None
        # Housekeeping goes to the General pile, never to the selected patient.
        assert not runtime.controller.services.tasks.list_for_day(
            patient.id, patient.hospital_days[0].id
        )
        tasks = runtime.controller.services.general_tasks.list()
        assert {t.title for t in tasks} == {"Update treatment sheet", "Call owner after rounds"}
        assert len(tasks) == pane.model.rowCount() == 2
        assert all(t.category is TaskCategory.HOUSEKEEPING for t in tasks)
        assert all(t.priority is ClinicalPriority.ROUTINE and not t.carry_forward for t in tasks)
        # Pressing Enter on an empty entry must not open a form or create another task.
        QTest.keyClick(pane.quick_entry, Qt.Key.Key_Return)
        assert pane.model.rowCount() == 2
    finally:
        runtime.shutdown()


def test_all_lists_support_plain_quick_notes_and_add_button(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        runtime.controller.select_patient(patient.id)
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        board.set_arrangement("columns", tuple(board._pane_order))
        for category, pane in board.panes.items():
            pane.quick_entry.setText(f"Quick {category.value} note")
            pane.add_button.click()
            assert pane.quick_entry.text() == ""
            assert pane.model.rowCount() == 1
        tasks = runtime.controller.services.tasks.list_for_day(
            patient.id, patient.hospital_days[0].id
        )
        assert len(tasks) == 3
        assert TaskCategory.HOUSEKEEPING not in {t.category for t in tasks}
        assert [t.title for t in runtime.controller.services.general_tasks.list()] == [
            "Quick housekeeping note"
        ]
    finally:
        runtime.shutdown()


def test_patient_switch_keeps_each_draft_and_adds_to_latest_day(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        first = runtime.controller.services.patients.create(name="Bella", species="Canine")
        second = runtime.controller.services.patients.create(name="Luna", species="Feline")
        newest = runtime.controller.services.days.create(
            first.id, start_at=first.hospital_days[0].start_at + timedelta(days=1)
        )
        runtime.controller.select_patient(first.id)
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        pane = board.panes[TaskCategory.CLINICAL]
        pane.quick_entry.setText("Bella draft")
        runtime.controller.select_patient(second.id)
        assert pane.quick_entry.text() == ""
        assert "Luna" in board.quick_patient_label.text()
        pane.quick_entry.setText("Luna draft")
        runtime.controller.select_patient(first.id)
        assert pane.quick_entry.text() == "Bella draft"
        assert "Bella" in board.quick_patient_label.text()
        pane._add()
        assert [
            t.title for t in runtime.controller.services.tasks.list_for_day(first.id, newest.id)
        ] == ["Bella draft"]
        assert not runtime.controller.services.tasks.list_for_day(
            first.id, first.hospital_days[0].id
        )
        runtime.controller.select_patient(second.id)
        assert pane.quick_entry.text() == "Luna draft"
        assert not runtime.controller.services.tasks.list_for_day(
            second.id, second.hospital_days[0].id
        )
    finally:
        runtime.shutdown()


def test_failed_add_keeps_text_and_no_patient_disables_quick_entry(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        housekeeping = board.panes[TaskCategory.HOUSEKEEPING]
        assert housekeeping.quick_entry.isEnabled() and housekeeping.add_button.isEnabled()
        pane = board.panes[TaskCategory.CLINICAL]
        assert not pane.quick_entry.isEnabled() and not pane.add_button.isEnabled()
        assert "Select a patient" in board.quick_patient_label.text()
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        runtime.controller.select_patient(patient.id)
        assert pane.quick_entry.isEnabled()
        pane.quick_entry.setText("Keep this note")
        monkeypatch.setattr(runtime.controller, "add_board_task", lambda *args, **kwargs: None)
        pane._add()
        assert pane.quick_entry.text() == "Keep this note"
    finally:
        runtime.shutdown()


def test_edit_board_note_uses_only_text_and_preserves_existing_metadata(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        task = runtime.controller.services.tasks.create(
            patient.id,
            patient.hospital_days[0].id,
            title="Old note",
            category=TaskCategory.HOUSEKEEPING,
            priority=ClinicalPriority.URGENT,
        )
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        pane = board.panes[TaskCategory.HOUSEKEEPING]
        pane.list_view.setCurrentIndex(pane.model.index_for(task.id))
        monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Updated note", True))
        pane._edit()
        stored = runtime.controller.services.general_tasks.list()[0]
        assert stored.title == "Updated note"
        assert stored.priority is ClinicalPriority.URGENT
        assert stored.category is TaskCategory.HOUSEKEEPING
        assert not stored.carry_forward
    finally:
        runtime.shutdown()
