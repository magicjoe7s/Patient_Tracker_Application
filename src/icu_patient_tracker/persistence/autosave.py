"""UI-independent debounced autosave primitives with explicit failure recovery."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Protocol

from icu_patient_tracker.persistence.exceptions import AutosaveError


class Clock(Protocol):
    """Monotonic time source that tests can control without sleeping."""

    def monotonic(self) -> float:
        """Return monotonic seconds."""
        ...


class SystemClock:
    """Production monotonic time source."""

    def monotonic(self) -> float:
        """Return operating-system monotonic seconds."""
        return time.monotonic()


class AutosaveController:
    """Coalesce dirty notifications and invoke one caller-supplied atomic save operation."""

    def __init__(
        self,
        save_operation: Callable[[], None],
        *,
        clock: Clock | None = None,
        debounce_seconds: float = 2.0,
        retry_seconds: float = 5.0,
    ) -> None:
        if debounce_seconds < 0:
            raise ValueError("debounce_seconds must not be negative.")
        if retry_seconds < 0:
            raise ValueError("retry_seconds must not be negative.")
        self._save_operation = save_operation
        self._clock = clock or SystemClock()
        self._debounce_seconds = debounce_seconds
        self._retry_seconds = retry_seconds
        self._deadline: float | None = None
        self._last_error: AutosaveError | None = None
        self._logger = logging.getLogger(__name__)
        self._condition = threading.Condition()
        self._generation = 0
        self._saving = False
        self.is_dirty = False
        self.is_paused = False

    @property
    def deadline(self) -> float | None:
        """Return the current monotonic deadline for scheduler integration."""
        with self._condition:
            return self._deadline

    @property
    def last_error(self) -> AutosaveError | None:
        """Return the most recent visible failure until a save succeeds."""
        with self._condition:
            return self._last_error

    def is_due(self) -> bool:
        """Report whether a worker should be started for pending persistence."""
        with self._condition:
            return bool(
                self.is_dirty
                and not self.is_paused
                and not self._saving
                and self._deadline is not None
                and self._clock.monotonic() >= self._deadline
            )

    def mark_dirty(self) -> bool:
        """Mark unsaved state and report whether this begins a dirty period."""
        with self._condition:
            newly_dirty = not self.is_dirty
            self._generation += 1
            self.is_dirty = True
            if not self.is_paused:
                self._deadline = self._clock.monotonic() + self._debounce_seconds
            return newly_dirty

    def poll(self) -> bool:
        """Flush once when due; return whether a save occurred."""
        if not self.is_due():
            return False
        return self.save_now()

    def save_now(self) -> bool:
        """Explicitly flush dirty state through the caller's transactional operation."""
        with self._condition:
            while self._saving:
                self._condition.wait()
            if not self.is_dirty:
                return False
            self._saving = True
            generation = self._generation
        try:
            self._save_operation()
        except Exception as error:
            autosave_error = AutosaveError("Autosave failed; unsaved state was retained.")
            with self._condition:
                self._last_error = autosave_error
                self.is_paused = True
                self._deadline = None
                self._saving = False
                self._condition.notify_all()
            self._logger.exception("Autosave failed and automatic retries were paused")
            raise autosave_error from error
        with self._condition:
            unchanged = generation == self._generation
            self.is_dirty = not unchanged
            self.is_paused = False
            if unchanged:
                self._deadline = None
            self._last_error = None
            self._saving = False
            self._condition.notify_all()
        return True

    def schedule_retry(self) -> None:
        """Resume a failed dirty save after an explicit recovery decision."""
        with self._condition:
            if not self.is_dirty:
                return
            self.is_paused = False
            self._deadline = self._clock.monotonic() + self._retry_seconds

    def shutdown(self) -> bool:
        """Synchronously flush pending work or expose the failure to the caller."""
        return self.save_now()
