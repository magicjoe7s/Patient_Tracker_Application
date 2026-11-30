"""Slow searches must leave the GUI responsive and never display stale results."""

from threading import Event, get_ident

from PySide6.QtTest import QTest

from icu_patient_tracker.ui.background_search import BackgroundSearch
from tests.ui.test_main_window import make_runtime
from tests.ui.wait import wait_for


def test_background_search_discards_stale_result_and_coalesces_typing(tmp_path):
    runtime = make_runtime(tmp_path)
    release = Event()
    entered = Event()
    calls = []
    results = []
    worker_threads = []
    search = BackgroundSearch(runtime.window)
    search.ready.connect(results.append)
    gui_thread = get_ident()

    def slow():
        worker_threads.append(get_ident())
        entered.set()
        release.wait(5)
        return ("old",)

    def latest():
        calls.append("latest")
        return ("latest",)

    try:
        search.request(slow)
        assert wait_for(entered.is_set)
        search.request(lambda: calls.append("discarded") or ())
        search.request(latest)
        QTest.qWait(200)
        assert results == []
        assert calls == []
        release.set()
        assert wait_for(lambda: bool(results))
        assert results == [("latest",)]
        assert calls == ["latest"]
        assert worker_threads[0] != gui_thread
    finally:
        release.set()
        runtime.shutdown()
