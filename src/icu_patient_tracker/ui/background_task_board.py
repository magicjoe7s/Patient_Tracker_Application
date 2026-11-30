"""Load one shared Task Board snapshot without blocking the GUI thread."""

from collections.abc import Callable

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from icu_patient_tracker.services.task_service import TaskBoardRow


class _Signals(QObject):
    completed = Signal(int, object, str)


class _BoardJob(QRunnable):
    def __init__(self, revision: int, operation: Callable[[], tuple[TaskBoardRow, ...]]) -> None:
        super().__init__()
        self.revision = revision
        self.operation = operation
        self.signals = _Signals()

    def run(self) -> None:
        try:
            rows = self.operation()
        except Exception as error:
            self.signals.completed.emit(self.revision, None, str(error) or type(error).__name__)
        else:
            self.signals.completed.emit(self.revision, rows, "")


class BackgroundTaskBoard(QObject):
    """Keep at most one read running and discard results superseded by newer changes."""

    ready = Signal(object)
    failed = Signal(str)

    def __init__(
        self, operation: Callable[[], tuple[TaskBoardRow, ...]], parent: QObject
    ) -> None:
        super().__init__(parent)
        self._operation = operation
        self._revision = 0
        self._job: _BoardJob | None = None
        self._pending = False

    def cancel(self) -> None:
        self._revision += 1
        self._pending = False

    def request(self) -> None:
        self._revision += 1
        self._pending = True
        self._start()

    def _start(self) -> None:
        if self._job is not None or not self._pending:
            return
        self._pending = False
        job = _BoardJob(self._revision, self._operation)
        self._job = job
        job.signals.completed.connect(self._completed)
        QThreadPool.globalInstance().start(job)

    @Slot(int, object, str)
    def _completed(self, revision: int, rows: object, error: str) -> None:
        self._job = None
        if revision == self._revision:
            if error:
                self.failed.emit(error)
            else:
                self.ready.emit(rows)
        self._start()
