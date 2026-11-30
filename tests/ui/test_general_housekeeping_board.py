"""The task board and day panel keep housekeeping in the General pile."""

from PySide6.QtWidgets import QInputDialog

from icu_patient_tracker.domain.enums import TaskCategory, TaskStatus
from icu_patient_tracker.domain.general_task import GENERAL_ID
from tests.ui.test_task_board_workflow import _runtime
from tests.ui.wait import wait_for


def test_board_general_row_toggles_edits_and_deletes_without_a_patient(tmp_path, monkeypatch):
    runtime = _runtime(tmp_path)
    try:
        controller = runtime.controller
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        pane = board.panes[TaskCategory.HOUSEKEEPING]
        pane.hide_completed.setChecked(False)
        pane.quick_entry.setText("Tell nights about bed 4")
        pane._add()

        (row,) = controller.task_board(TaskCategory.HOUSEKEEPING, include_completed=True)
        assert row.patient_id == GENERAL_ID and row.patient_name == "General"
        assert pane.model.rowCount() == 1
        assert not controller.select_task_board_row(row)

        assert controller.toggle_board_task(row)
        (row,) = controller.task_board(TaskCategory.HOUSEKEEPING, include_completed=True)
        assert row.task.status is TaskStatus.COMPLETED

        pane.refresh()
        pane.list_view.setCurrentIndex(pane.model.index_for(row.task.id))
        monkeypatch.setattr(QInputDialog, "getText", lambda *args, **kwargs: ("Bed 5", True))
        pane._edit()
        assert controller.services.general_tasks.list()[0].title == "Bed 5"

        (row,) = controller.task_board(TaskCategory.HOUSEKEEPING, include_completed=True)
        assert controller.delete_board_task_lineage(row) == 1
        assert controller.services.general_tasks.list() == ()
    finally:
        runtime.shutdown()


def test_refiling_a_patient_task_as_housekeeping_moves_it_to_general(tmp_path):
    runtime = _runtime(tmp_path)
    try:
        controller = runtime.controller
        patient = controller.services.patients.create(name="Bella", species="Canine")
        assert controller.select_patient(patient.id)
        task = controller.add_task("Mention bed 4 at handoff")
        assert task is not None

        assert controller.update_task(
            task.id, title="Mention bed 4 at handoff", category=TaskCategory.HOUSEKEEPING
        )

        assert controller.tasks() == ()
        (moved,) = controller.services.general_tasks.list()
        assert moved.title == "Mention bed 4 at handoff"
        assert moved.description == "From Bella"
    finally:
        runtime.shutdown()
