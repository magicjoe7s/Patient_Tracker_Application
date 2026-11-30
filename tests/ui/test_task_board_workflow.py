"""Four-pane task board and focused diagnostics integration tests."""

from datetime import timedelta
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from icu_patient_tracker.app.bootstrap import ApplicationRuntime, create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.dialogs.task_board_dialog import CHECKBOX_HIDE_DELAY_MS
from icu_patient_tracker.domain.enums import TaskCategory, TaskStatus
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


def test_main_window_opens_four_derived_task_panes(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        day = patient.hospital_days[0]
        for category in (
            TaskCategory.CLINICAL,
            TaskCategory.POCUS,
            TaskCategory.DIAGNOSTIC,
            TaskCategory.HOUSEKEEPING,
        ):
            runtime.controller.services.tasks.create(
                patient.id,
                day.id,
                title=category.value,
                category=category,
            )

        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog

        assert board is not None and board.isVisible()
        assert wait_for(lambda: board._loaded)
        assert set(board.panes) == {
            TaskCategory.CLINICAL,
            TaskCategory.POCUS,
            TaskCategory.DIAGNOSTIC,
            TaskCategory.HOUSEKEEPING,
        }
        assert all(pane.model.rowCount() == 1 for pane in board.panes.values())
        assert all(toggle.isChecked() for toggle in board.category_toggles.values())
        board.category_toggles[TaskCategory.POCUS].setChecked(False)
        assert board.panes[TaskCategory.POCUS].isHidden()
        assert not board.panes[TaskCategory.CLINICAL].isHidden()
        assert "task_board" in runtime.window.actions_by_name
        assert "pending_diagnostics" in runtime.window.actions_by_name

        QTest.keyClick(board, Qt.Key.Key_Escape)
        runtime.application.processEvents()
        assert not board.isVisible()
    finally:
        runtime.shutdown()


def test_board_mutation_refreshes_all_task_surfaces_and_activation_navigates(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    try:
        first = runtime.controller.services.patients.create(name="First", species="Canine")
        second = runtime.controller.services.patients.create(name="Second", species="Feline")
        first_day = first.hospital_days[0]
        second_day = runtime.controller.services.days.create(
            first.id,
            start_at=first_day.start_at + timedelta(days=1),
        )
        runtime.controller.services.tasks.create(
            first.id,
            second_day.id,
            title="Call owner",
            category=TaskCategory.CLINICAL,
        )
        assert runtime.controller.select_patient(second.id)
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert board is not None
        assert wait_for(lambda: board._loaded)
        pane = board.panes[TaskCategory.CLINICAL]
        pane.list_view.setCurrentIndex(pane.model.index(0, 0))
        row = pane.selected_row()
        assert row is not None

        pane._toggle()

        assert pane.model.rowCount() == 0
        stored = runtime.controller.services.tasks.list_for_day(first.id, second_day.id)
        assert stored[0].status is TaskStatus.COMPLETED

        pane.hide_completed.setChecked(False)
        runtime.window.workspace.tasks.hide_completed.setChecked(False)
        pane.list_view.setCurrentIndex(pane.model.index(0, 0))
        pane._navigate()

        assert runtime.controller.context.patient_id == first.id
        assert runtime.controller.context.hospital_day_id == second_day.id
        assert not board.isVisible()
        assert runtime.window.workspace.tasks.model.rowCount() == 1
    finally:
        runtime.shutdown()


def test_checked_board_rows_hide_independently_before_persistence(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        day = patient.hospital_days[0]
        assert runtime.controller.select_patient(patient.id)
        task = runtime.controller.services.tasks.create(
            patient.id,
            day.id,
            title="Call owner",
            category=TaskCategory.CLINICAL,
        )
        second_task = runtime.controller.services.tasks.create(
            patient.id,
            day.id,
            title="Update treatment sheet",
            category=TaskCategory.CLINICAL,
        )
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert board is not None
        assert wait_for(lambda: board._loaded)
        pane = board.panes[TaskCategory.CLINICAL]
        index = pane.model.index_for(task.id)
        second_index = pane.model.index_for(second_task.id)

        assert 300 <= CHECKBOX_HIDE_DELAY_MS <= 500
        assert pane.model.setData(
            index,
            Qt.CheckState.Checked,
            Qt.ItemDataRole.CheckStateRole,
        )
        assert pane.model.setData(
            second_index,
            Qt.CheckState.Checked,
            Qt.ItemDataRole.CheckStateRole,
        )
        assert pane._check_timers[task.id] is not pane._check_timers[second_task.id]
        assert pane._check_timers[task.id].interval() == CHECKBOX_HIDE_DELAY_MS
        assert pane._check_timers[second_task.id].interval() == CHECKBOX_HIDE_DELAY_MS

        pane._check_timers[task.id].stop()
        pane._hide_checked_row(task.id)

        assert pane.model.identifiers() == (second_task.id,)
        assert task.status is TaskStatus.PENDING

        pane._check_timers[second_task.id].stop()
        pane._hide_checked_row(second_task.id)
        assert pane.model.rowCount() == 0

        pane._commit_timer.stop()
        pane._flush_checkbox_changes()
        stored = runtime.controller.services.tasks.list_for_day(patient.id, day.id)
        assert all(item.status is TaskStatus.COMPLETED for item in stored)
    finally:
        runtime.shutdown()


def test_pending_diagnostics_is_selected_day_focused_and_event_refreshed(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        day = patient.hospital_days[0]
        assert runtime.controller.select_patient(patient.id)
        runtime.controller.services.tasks.create(
            patient.id,
            day.id,
            title="Recheck lactate",
            category=TaskCategory.DIAGNOSTIC,
        )
        runtime.controller.services.tasks.create(
            patient.id,
            day.id,
            title="Call owner",
            category=TaskCategory.CLINICAL,
        )
        runtime.window.workspace.charting.refresh_diagnostic_results(force=True)
        assert "Recheck lactate" in (
            runtime.window.workspace.charting.diagnostic_summary.toPlainText()
        )
        runtime.window._show_pending_diagnostics()
        dialog = runtime.window._pending_diagnostics_dialog
        assert dialog is not None
        assert dialog.model.rowCount() == 1
        assert "Bella" in dialog.patient_label.text()

        runtime.controller.services.tasks.create(
            patient.id,
            day.id,
            title="Recheck PCV",
            category=TaskCategory.DIAGNOSTIC,
        )
        runtime.application.processEvents()

        assert dialog.model.rowCount() == 2
    finally:
        runtime.shutdown()


def test_diagnostic_board_checkbox_updates_notes_without_markdown_in_label(tmp_path: Path) -> None:
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        day = patient.hospital_days[0]
        assert runtime.controller.select_patient(patient.id)
        task = runtime.controller.services.tasks.create(
            patient.id, day.id, title="CBC", category=TaskCategory.DIAGNOSTIC,
        )
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert board is not None
        assert wait_for(lambda: board._loaded)
        pane = board.panes[TaskCategory.DIAGNOSTIC]
        pane.hide_completed.setChecked(False)

        for checked, marker in ((True, "x"), (False, " ")):
            index = pane.model.index_for(task.id)
            assert str(index.data()).splitlines()[0] == "CBC"
            assert index.data(Qt.ItemDataRole.CheckStateRole) == (
                Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked
            )
            assert pane.model.setData(
                index,
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked,
                Qt.ItemDataRole.CheckStateRole,
            )
            expected = f"- [{marker}] CBC"
            assert wait_for(
                lambda expected=expected: (
                    runtime.controller.diagnostic_text(patient.id, day.id) == expected
                )
            )
            index = pane.model.index_for(task.id)
            assert str(index.data()).splitlines()[0] == "CBC"
            assert index.data(Qt.ItemDataRole.CheckStateRole) == (
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )
            assert runtime.window.workspace.charting.diagnostic_summary.toPlainText() == expected

        runtime.controller.record_diagnostic_result(
            patient.id, day.id, task.id, "Within reference range", complete=True,
        )
        board.refresh()
        assert str(pane.model.index_for(task.id).data()).splitlines()[0] == (
            "CBC: Within reference range"
        )
        assert runtime.controller.diagnostic_text(patient.id, day.id) == (
            "- [x] CBC: Within reference range"
        )
    finally:
        runtime.shutdown()


def test_double_clicking_board_diagnostic_opens_capture_and_restores_board(
    tmp_path: Path,
) -> None:
    runtime = _runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        day = patient.hospital_days[0]
        task = runtime.controller.services.tasks.create(
            patient.id,
            day.id,
            title="CBC",
            category=TaskCategory.DIAGNOSTIC,
        )
        runtime.window._show_task_board()
        board = runtime.window._task_board_dialog
        assert board is not None
        assert wait_for(lambda: board._loaded)
        pane = board.panes[TaskCategory.DIAGNOSTIC]
        pane.list_view.setCurrentIndex(pane.model.index_for(task.id))

        pane._navigate()

        dialog = runtime.window._diagnostic_result_dialog
        assert dialog is not None and dialog.isVisible()
        assert dialog.current_task_id() == task.id
        assert board.isMinimized()

        dialog.hide()
        runtime.application.processEvents()
        assert not board.isMinimized()
        assert board.isVisible()
    finally:
        runtime.shutdown()
