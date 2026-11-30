"""Hotkey opening must stay responsive during slow reads and ignore stale snapshots."""

from threading import Event, get_ident

from PySide6.QtCore import QTimer

from icu_patient_tracker.domain.enums import TaskCategory, TaskStatus
from tests.ui.test_panels import make_selected_runtime
from tests.ui.wait import wait_for


def test_hotkey_shows_and_hides_board_without_waiting_for_data(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    release = Event()
    entered = Event()
    calls = []
    service = runtime.controller.services.tasks
    original = service.board
    gui_thread = get_ident()

    def slow(**kwargs):
        calls.append((get_ident(), kwargs))
        entered.set()
        release.wait(10)
        return original(**kwargs)

    monkeypatch.setattr(service, "board", slow)
    try:
        runtime.window.toggle_task_board()
        board = runtime.window._task_board_dialog
        assert board.isVisible()
        assert board.load_status.isVisible()
        assert not release.is_set()
        assert wait_for(entered.is_set)
        assert len(calls) == 1
        assert calls[0][0] != gui_thread
        assert calls[0][1] == {"category": None, "include_completed": True}
        heartbeat = []
        QTimer.singleShot(0, lambda: heartbeat.append(True))
        assert wait_for(lambda: bool(heartbeat))

        runtime.window.toggle_task_board()
        assert not board.isVisible()
        runtime.window.toggle_task_board()
        assert board.isVisible()
        assert len(calls) == 1  # Reopening coalesces behind the one outstanding read.
        release.set()
        assert wait_for(lambda: board._loaded)
        assert len(calls) == 2
    finally:
        release.set()
        runtime.shutdown()


def test_all_four_panes_share_one_read_and_filter_without_reloading(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    service = runtime.controller.services.tasks
    original = service.board
    calls = []
    try:
        for category in (
            TaskCategory.CLINICAL, TaskCategory.DIAGNOSTIC,
            TaskCategory.POCUS, TaskCategory.HOUSEKEEPING,
        ):
            assert runtime.controller.add_task(category.value, category=category)

        def counted(**kwargs):
            calls.append(kwargs)
            return original(**kwargs)

        monkeypatch.setattr(service, "board", counted)
        runtime.window.toggle_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: board._loaded)
        assert calls == [{"category": None, "include_completed": True}]
        assert all(pane.model.rowCount() == 1 for pane in board.panes.values())
        calls.clear()
        board.refresh()
        assert calls == [{"category": None, "include_completed": True}]
        calls.clear()
        board.panes[TaskCategory.CLINICAL].hide_completed.setChecked(False)
        assert calls == []
    finally:
        runtime.shutdown()


def test_slow_snapshot_cannot_undo_a_newer_task_completion(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    release = Event()
    entered = Event()
    service = runtime.controller.services.tasks
    original = service.board
    calls = []
    try:
        task = runtime.controller.add_task("Call owner")

        def stale_first(**kwargs):
            rows = original(**kwargs)
            calls.append(True)
            if len(calls) == 1:
                entered.set()
                release.wait(10)
            return rows

        monkeypatch.setattr(service, "board", stale_first)
        runtime.window.toggle_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(entered.is_set)
        service.complete_from(task.patient_id, task.id)
        pane = board.panes[TaskCategory.CLINICAL]
        assert board._loaded
        assert pane.model.rowCount() == 0
        release.set()
        assert wait_for(lambda: board._reader._job is None)
        assert pane.model.rowCount() == 0
        pane.hide_completed.setChecked(False)
        assert pane.model.rowCount() == 1
        assert pane._rows[task.id].task.status is TaskStatus.COMPLETED
    finally:
        release.set()
        runtime.shutdown()


def test_failed_load_shows_retry_message_and_recovers(tmp_path, monkeypatch):
    runtime = make_selected_runtime(tmp_path)
    service = runtime.controller.services.tasks
    original = service.board

    def failing(**_kwargs):
        raise RuntimeError("Read failed")

    monkeypatch.setattr(service, "board", failing)
    try:
        runtime.window.toggle_task_board()
        board = runtime.window._task_board_dialog
        assert wait_for(lambda: "Could not load" in board.load_status.text())
        assert board.isVisible()
        monkeypatch.setattr(service, "board", original)
        board.request_refresh()
        assert wait_for(lambda: board._loaded)
        assert board.load_status.isHidden()
    finally:
        runtime.shutdown()
