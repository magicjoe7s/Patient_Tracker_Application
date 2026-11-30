"""Qt timer adapter for the framework-independent autosave coordinator."""

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from icu_patient_tracker.services.autosave_coordinator import AutosaveCoordinator
from icu_patient_tracker.services.exceptions import AutosaveServiceError


class QtAutosaveAdapter(QObject):
    """Poll one shared autosave coordinator without creating per-widget timers."""

    failure = Signal(str)

    def __init__(self, coordinator: AutosaveCoordinator, interval_ms: int = 250) -> None:
        super().__init__()
        self._coordinator = coordinator
        self._stopped = False
        self._timer = QTimer(self)
        self._poll_queued = False
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._poll_when_idle)
        self._job: _AutosaveJob | None = None
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self._poll)

    def start(self) -> None:
        self._stopped = False
        self._timer.start()

    def stop(self) -> None:
        self._stopped = True
        self._timer.stop()
        if self._idle_timer.isActive():
            self._idle_timer.stop()
            self._poll_queued = False
        if self._job is not None:
            self._job.wait()

    @property
    def is_active(self) -> bool:
        return self._timer.isActive()

    def _poll(self) -> None:
        if self._stopped or self._poll_queued:
            return
        self._poll_queued = True
        self._idle_timer.start(0)

    def _poll_when_idle(self) -> None:
        """Start due persistence after Qt returns to its queue, off the GUI thread."""
        self._poll_queued = False
        if self._stopped or self._job is not None or not self._coordinator.is_due():
            return
        job = _AutosaveJob(self._coordinator, self)
        self._job = job
        job.failure.connect(self._save_failed)
        job.finished.connect(self._job_finished)
        job.start()

    def _save_failed(self, message: str) -> None:
        if self._stopped:
            return
        self._timer.stop()
        self.failure.emit(message)

    def _job_finished(self) -> None:
        if self._job is not None:
            self._job.deleteLater()
            self._job = None


class _AutosaveJob(QThread):
    failure = Signal(str)

    def __init__(self, coordinator: AutosaveCoordinator, parent: QObject) -> None:
        super().__init__(parent)
        self._coordinator = coordinator

    def run(self) -> None:
        try:
            self._coordinator.poll()
        except AutosaveServiceError as error:
            self.failure.emit(str(error))
