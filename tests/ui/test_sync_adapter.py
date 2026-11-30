"""Sync does not block startup or run network calls on the GUI thread."""

import json
from threading import Event, get_ident
from types import SimpleNamespace
from uuid import uuid4

from PySide6.QtTest import QTest

from icu_patient_tracker.ui.autosave_adapter import QtAutosaveAdapter
from tests.ui.test_main_window import make_runtime


def test_email_is_saved_without_a_password(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        adapter = runtime.sync
        adapter.email = "test@example.test"
        adapter._save_connection()
        saved = json.loads(adapter.path.read_text(encoding="utf-8"))
        assert saved["email"] == "test@example.test"
        assert saved["version"] == 2
        assert saved["device_id"] == str(adapter.device_id)
        assert saved["workspace_id"] == ""
        assert "password" not in saved
    finally:
        runtime.shutdown()


def test_sync_failure_explains_issue_in_status_and_settings(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        adapter = runtime.sync
        assert adapter is not None
        adapter._show_failure("Supabase rejected the sync request (HTTP 400, code PGRST202).")
        assert "click for details" in adapter.button.text()
        assert "HTTP 400" in adapter.button.toolTip()
        assert "PGRST202" in adapter.last_error
    finally:
        runtime.shutdown()


def test_account_lock_disables_and_restores_clinical_surfaces(tmp_path):
    runtime = make_runtime(tmp_path)
    try:
        adapter = runtime.sync
        assert adapter is not None
        adapter._set_locked(True)
        assert adapter.locked
        assert runtime.window._account_locked
        assert not runtime.window.centralWidget().isEnabled()

        adapter._set_locked(False)
        assert not adapter.locked
        assert not runtime.window._account_locked
        assert runtime.window.centralWidget().isEnabled()
    finally:
        runtime.shutdown()


def test_unpaired_startup_never_starts_network_and_worker_returns_to_gui(tmp_path):
    runtime = make_runtime(tmp_path)
    release = Event()
    entered = Event()
    callbacks = []
    gui_thread = get_ident()
    adapter = runtime.sync
    try:
        assert adapter is not None
        adapter.tick()
        assert adapter.job is None
        assert adapter.auth is None

        def request():
            entered.set()
            release.wait(5)
            return get_ident()

        adapter._start_job(request, lambda worker: callbacks.append((worker, get_ident())))
        assert entered.wait(2)
        runtime.application.processEvents()
        assert callbacks == []
        release.set()
        for _ in range(100):
            QTest.qWait(10)
            if callbacks and adapter.job is None:
                break
        assert callbacks[0][0] != gui_thread
        assert callbacks[0][1] == gui_thread
        assert adapter.job is None
    finally:
        release.set()
        runtime.shutdown()


def test_automatic_sync_is_twice_daily_while_manual_sync_bypasses_limit(
    tmp_path, monkeypatch
):
    runtime = make_runtime(tmp_path)
    adapter = runtime.sync
    clock = [0.0]
    exchanges: list[float] = []

    class Gateway:
        def push(self, **_kwargs):
            return ()

        def changes(self, **_kwargs):
            exchanges.append(clock[0])
            return SimpleNamespace(changes=(), next_cursor=0, has_more=False)

    try:
        assert adapter is not None
        adapter.enabled = True
        adapter.workspace_id = uuid4()
        adapter.gateway = Gateway()  # type: ignore[assignment]
        adapter._monotonic = lambda: clock[0]
        monkeypatch.setattr(adapter.service, "prepare", lambda _device_id: ((), 0))
        monkeypatch.setattr(
            adapter.service,
            "finish",
            lambda _operations, _results, _page, _device_id: (False, 0, 0),
        )
        monkeypatch.setattr(
            adapter,
            "_start_job",
            lambda operation, success: success(operation()),
        )

        assert adapter.timer.interval() == 12 * 60 * 60 * 1000
        assert not hasattr(adapter, "save_timer")
        adapter.tick()
        adapter.tick()
        assert exchanges == [0.0]

        clock[0] = 120.0
        adapter.tick(manual=True)
        assert exchanges == [0.0, 120.0]

        clock[0] = 3600.0
        adapter.tick()
        assert exchanges == [0.0, 120.0]

        clock[0] = 12 * 60 * 60
        adapter.tick()
        assert exchanges == [0.0, 120.0, 12 * 60 * 60]
        assert "Last completed:" in adapter.button.toolTip()
        assert "Next automatic attempt:" in adapter.button.toolTip()
    finally:
        runtime.shutdown()


def test_sync_now_button_requests_manual_sync_without_changing_login(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path)
    try:
        adapter = runtime.sync
        assert adapter is not None
        calls = []
        original_auth = adapter.auth
        adapter.enabled = True
        adapter.workspace_id = uuid4()
        adapter.sync_now_button.setEnabled(True)
        monkeypatch.setattr(adapter, "tick", lambda *, manual=False: calls.append(manual))

        adapter.sync_now_button.click()

        assert calls == [True]
        assert adapter.enabled
        assert adapter.auth is original_auth
    finally:
        runtime.shutdown()


def test_shutdown_sync_bypasses_schedule_and_completes_all_pages(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path)
    adapter = runtime.sync
    cursors: list[int] = []

    class Gateway:
        def push(self, **_kwargs):
            return ()

        def changes(self, *, after, **_kwargs):
            cursors.append(after)
            return SimpleNamespace(
                changes=(), next_cursor=after + 1, has_more=after == 0
            )

    try:
        assert adapter is not None
        adapter.enabled = True
        adapter.workspace_id = uuid4()
        adapter.gateway = Gateway()  # type: ignore[assignment]
        monkeypatch.setattr(adapter.controller, "flush_pending", lambda: True)
        monkeypatch.setattr(
            adapter.service, "prepare", lambda _device_id: ((), len(cursors))
        )
        monkeypatch.setattr(
            adapter.service,
            "finish",
            lambda _operations, _results, page, _device_id: (
                False,
                0,
                0,
            ),
        )
        monkeypatch.setattr(
            "icu_patient_tracker.ui.sync_adapter.validate_change_page",
            lambda *_args: None,
        )
        adapter._last_automatic_sync_at = adapter._monotonic()

        assert adapter.sync_before_shutdown()
        assert cursors == [0, 1]
        assert adapter.button.text() == "Sync: Synced"
    finally:
        adapter.enabled = False
        runtime.shutdown()


def test_runtime_requests_final_sync_before_stopping_adapter(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path)
    adapter = runtime.sync
    calls: list[str] = []
    assert adapter is not None
    monkeypatch.setattr(adapter, "sync_before_shutdown", lambda: calls.append("sync") or True)
    monkeypatch.setattr(adapter, "stop", lambda: calls.append("stop"))

    assert runtime.shutdown()
    assert calls == ["sync", "stop"]


def test_due_autosave_persistence_runs_off_the_gui_thread(tmp_path) -> None:
    runtime = make_runtime(tmp_path)
    gui_thread = get_ident()
    worker_threads: list[int] = []

    class Coordinator:
        def is_due(self) -> bool:
            return True

        def poll(self) -> bool:
            worker_threads.append(get_ident())
            return True

    adapter = QtAutosaveAdapter(Coordinator())  # type: ignore[arg-type]
    try:
        adapter._poll_when_idle()
        for _ in range(100):
            QTest.qWait(10)
            if worker_threads and adapter._job is None:
                break
        assert worker_threads
        assert worker_threads[0] != gui_thread
    finally:
        adapter.stop()
        runtime.shutdown()
