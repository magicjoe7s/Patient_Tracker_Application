"""Debounced search with one running job and only the latest pending query."""

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Signal, Slot

from icu_patient_tracker.services.search_service import SearchResult


class _Signals(QObject):
    completed = Signal(int, object)


class _SearchJob(QRunnable):
    def __init__(self, revision: int, operation: Callable[[], tuple[SearchResult, ...]]) -> None:
        super().__init__()
        self.revision = revision
        self.operation = operation
        self.signals = _Signals()

    def run(self) -> None:
        try:
            result = self.operation()
        except Exception:
            result = None
        self.signals.completed.emit(self.revision, result)


class BackgroundSearch(QObject):
    ready = Signal(object)
    failed = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._revision = 0
        self._job: _SearchJob | None = None
        self._pending: Callable[[], tuple[SearchResult, ...]] | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(150)
        self._timer.timeout.connect(self._start)

    def cancel(self) -> None:
        self._revision += 1
        self._pending = None
        self._timer.stop()

    def request(self, operation: Callable[[], tuple[SearchResult, ...]]) -> None:
        self.cancel()
        self._pending = operation
        self._timer.start()

    def _start(self) -> None:
        if self._job is not None or self._pending is None:
            return
        job = _SearchJob(self._revision, self._pending)
        self._pending = None
        self._job = job
        job.signals.completed.connect(self._completed)
        QThreadPool.globalInstance().start(job)

    @Slot(int, object)
    def _completed(self, revision: int, result: object) -> None:
        self._job = None
        if revision == self._revision:
            if result is None:
                self.failed.emit()
            else:
                self.ready.emit(result)
        if not self._timer.isActive():
            self._start()
