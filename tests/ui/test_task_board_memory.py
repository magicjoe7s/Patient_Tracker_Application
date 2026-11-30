"""Board choices and visual arrangement persist independently of clinical task data."""

from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QComboBox, QDialog, QListWidget, QPushButton

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.dialogs.task_board_dialog import BOARD_LAYOUT_PREFERENCE, TaskBoardDialog
from icu_patient_tracker.domain.enums import TaskCategory
from tests.ui.test_task_board_workflow import _runtime
from tests.ui.wait import wait_for


def test_board_memory_restores_after_application_restart(tmp_path: Path):
    runtime = _runtime(tmp_path)
    try:
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        order = (
            TaskCategory.CLINICAL,
            TaskCategory.HOUSEKEEPING,
            TaskCategory.DIAGNOSTIC,
            TaskCategory.POCUS,
        )
        board.set_arrangement("stacked", order)
        board.category_toggles[TaskCategory.DIAGNOSTIC].setChecked(False)
        board.category_toggles[TaskCategory.POCUS].setChecked(False)
        board.panes[TaskCategory.CLINICAL].hide_completed.setChecked(False)
        board.resize(1150, 780)
        runtime.application.processEvents()
        board.splitter.setSizes([270, 470, 0, 0])
        board.hide()
        state = runtime.controller.settings().user_preferences[BOARD_LAYOUT_PREFERENCE]
        assert state["visible_categories"] == ["clinical", "housekeeping"]
        assert state["order"] == [c.value for c in order]
        assert state["layout"] == "stacked"
        assert state["geometry"]
        assert state["splitters"][0][0] > 0
    finally:
        runtime.shutdown()

    reopened = create_runtime(["icu-patient-tracker"], tmp_path / "config.json")
    try:
        reopened.window._show_task_board()
        board = reopened.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        assert board._layout_mode == "stacked"
        assert [board.splitter.widget(i)._category for i in range(4)] == list(order)
        assert board.category_toggles[TaskCategory.CLINICAL].isChecked()
        assert board.category_toggles[TaskCategory.HOUSEKEEPING].isChecked()
        assert not board.category_toggles[TaskCategory.DIAGNOSTIC].isChecked()
        assert not board.category_toggles[TaskCategory.POCUS].isChecked()
        assert board.panes[TaskCategory.POCUS].isHidden()
        assert not board.panes[TaskCategory.CLINICAL].hide_completed.isChecked()
        actual = board.splitter.sizes()
        expected = state["splitters"][0]
        assert abs(actual[0] / sum(actual) - expected[0] / sum(expected)) < 0.1
    finally:
        reopened.shutdown()


def test_grid_sizes_and_hidden_lists_survive_reopen_without_changing_tasks(tmp_path: Path):
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        runtime.controller.select_patient(patient.id)
        task = runtime.controller.add_task("Recheck")
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        order = tuple(reversed(board._pane_order))
        board.set_arrangement("grid", order)
        board._row_splitters[0].setSizes([600, 450])
        board.category_toggles[TaskCategory.DIAGNOSTIC].setChecked(False)
        board.category_toggles[TaskCategory.CLINICAL].setChecked(False)
        assert board._row_splitters[1].isHidden()
        board.hide()
        recreated = TaskBoardDialog(runtime.controller)
        recreated.show()
        assert wait_for(lambda: recreated._loaded)
        assert recreated._pane_order == list(order)
        assert recreated._row_splitters[1].isHidden()
        assert recreated._row_splitters[0].widget(0) is recreated.panes[order[0]]
        assert (
            runtime.controller.services.tasks.list_for_day(patient.id, patient.hospital_days[0].id)[
                0
            ].id
            == task.id
        )
        recreated.category_toggles[TaskCategory.CLINICAL].setChecked(True)
        assert not recreated._row_splitters[1].isHidden()
        recreated.close()
        board.set_arrangement("columns", tuple(board._pane_order))
        assert board.splitter.count() == 4
        board.close()
    finally:
        runtime.shutdown()


def test_arrangement_dialog_applies_order_and_layout(tmp_path: Path):
    runtime = _runtime(tmp_path)
    try:
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        original = list(board._pane_order)

        def arrange():
            dialog = board.findChild(QDialog)
            combo = dialog.findChild(QComboBox)
            combo.setCurrentIndex(combo.findData("columns"))
            order = dialog.findChild(QListWidget)
            order.setCurrentRow(0)
            next(b for b in dialog.findChildren(QPushButton) if b.text() == "Move Down").click()
            dialog.accept()

        QTimer.singleShot(0, arrange)
        board.arrange_button.click()
        assert board._layout_mode == "columns"
        assert board._pane_order == [original[1], original[0], *original[2:]]
        assert board.splitter.count() == 4
    finally:
        runtime.shutdown()


def test_invalid_saved_layout_uses_defaults(tmp_path: Path):
    runtime = _runtime(tmp_path)
    try:
        runtime.controller.update_settings(
            user_preferences={
                BOARD_LAYOUT_PREFERENCE: {
                    "layout": "unsupported",
                    "order": ["clinical", "clinical"],
                    "geometry": "invalid",
                    "splitters": [["bad"], [2**80, -1]],
                }
            }
        )
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        assert board._layout_mode == "grid"
        assert board._pane_order == [category for _, category in board._PANES]
        assert all(t.isChecked() for t in board.category_toggles.values())
        assert len(board._row_splitters) == 2
        # Changing divider sizes is saved without waiting for the window to close.
        board.resize(1400, 850)
        board._queue_layout_save()
        QTest.qWait(450)
        assert (
            runtime.controller.settings().user_preferences[BOARD_LAYOUT_PREFERENCE]["layout"]
            == "grid"
        )
    finally:
        runtime.shutdown()
