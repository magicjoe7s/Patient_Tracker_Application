"""Qt timer and platform-notification boundary for reminder services."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QApplication, QSystemTrayIcon

from icu_patient_tracker.services.reminder_service import (
    HOUSEKEEPING_HOURS,
    HourlyDigest,
    ReminderService,
)


class NotificationSink(Protocol):
    """Small boundary around platform notification delivery."""

    def show(self, title: str, message: str) -> bool:
        """Show a notification and report whether platform delivery was requested."""


class QtSystemTrayNotificationSink:
    """Best-effort OS notification implementation backed by Qt."""

    def __init__(self, tray_icon: QSystemTrayIcon | None = None) -> None:
        self._tray_icon = tray_icon or QSystemTrayIcon()
        self._owns_tray_icon = tray_icon is None
        application = QApplication.instance()
        if isinstance(application, QApplication):
            self._tray_icon.setIcon(application.windowIcon())
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray_icon.show()

    def show(self, title: str, message: str) -> bool:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return False
        self._tray_icon.showMessage(
            title,
            message,
            QSystemTrayIcon.MessageIcon.Information,
            10_000,
        )
        return True

    def close(self) -> None:
        """Release the process-lifetime tray icon."""
        if self._owns_tray_icon:
            self._tray_icon.hide()


class QtReminderAdapter(QObject):
    """Poll every minute while keeping calculations in the application service."""

    due_count_changed = Signal(int)
    alert_summary_ready = Signal(str)
    digest_ready = Signal(object)
    failure = Signal(str)

    def __init__(
        self,
        service: ReminderService,
        interval_ms: int = 60_000,
        *,
        notification_sink: NotificationSink | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__()
        self._service = service
        self._stopped = False
        self._polling = False
        self._last_failure: str | None = None
        self._now = now or (lambda: datetime.now(UTC))
        self._notification_sink = notification_sink or QtSystemTrayNotificationSink()
        self._timer = QTimer(self)
        self._timer.setInterval(interval_ms)
        self._timer.timeout.connect(self.poll)
        self._last_digest_hour: datetime | None = None
        self._digest_polled = False
        self._pending_digest: HourlyDigest | None = None
        self._displayed_digest: HourlyDigest | None = None
        self._digest_snoozed_until: datetime | None = None

    def start(self) -> None:
        self._stopped = False
        self.poll()
        if not self._stopped:
            self._timer.start()

    def stop(self) -> None:
        self._stopped = True
        self._timer.stop()
        close = getattr(self._notification_sink, "close", None)
        if callable(close):
            close()

    def poll(self) -> None:
        """Perform one deterministic poll; useful directly in headless tests."""
        if self._stopped or self._polling:
            return
        self._polling = True
        try:
            now = self._now()
            due = self._service.due()
            self.due_count_changed.emit(len(due))
            if due:
                summary = self._privacy_safe_summary(len(due))
                self.alert_summary_ready.emit(summary)
                self._notification_sink.show("ICU Patient Tracker", summary)
                self._service.mark_shown(reminder.id for reminder in due)
            self._poll_digest(now)
            self._last_failure = None
        except Exception as error:  # Qt callbacks cannot return errors to their caller.
            message = str(error)
            if not self._stopped and message != self._last_failure:
                self._last_failure = message
                self.failure.emit(message)
        finally:
            self._polling = False

    def snooze_digest(self) -> None:
        """Hide the current digest for the standard five-minute interval."""
        if self._displayed_digest is not None:
            self._pending_digest = self._displayed_digest
            self._digest_snoozed_until = self._now() + timedelta(minutes=5)

    def _poll_digest(self, now: datetime) -> None:
        if self._stopped:
            return
        hour = now.replace(minute=0, second=0, microsecond=0)
        first_poll = not self._digest_polled
        self._digest_polled = True
        if (
            first_poll
            and now.minute != 0
            and now.astimezone().hour not in HOUSEKEEPING_HOURS
        ):
            # Starting mid-hour skips that hour's clinical digest, but never the
            # housekeeping popup: launching at 9:04 should still show it.
            self._last_digest_hour = hour
            return
        if self._last_digest_hour != hour:
            digest = self._service.hourly_digest()
            # Mark the hour only after the digest was built, so a transient
            # failure is retried on the next poll instead of losing the hour.
            self._last_digest_hour = hour
            self._pending_digest = digest
            self._displayed_digest = None
            self._digest_snoozed_until = None
        if self._pending_digest is None:
            return
        if self._digest_snoozed_until is not None and now < self._digest_snoozed_until:
            return
        # Recheck snoozed work so completed tasks do not bring back an empty popup.
        digest = (
            self._service.hourly_digest()
            if self._digest_snoozed_until is not None
            else self._pending_digest
        )
        # Consume before notifying: a subscriber may snooze immediately.
        self._pending_digest = None
        self._digest_snoozed_until = None
        if not digest.has_content and not digest.is_housekeeping:
            self._displayed_digest = None
            return
        self._displayed_digest = digest
        self.digest_ready.emit(self._displayed_digest)

    @staticmethod
    def _privacy_safe_summary(due_count: int) -> str:
        visible_count = min(due_count, 3)
        lines = ["A scheduled reminder is due." for _ in range(visible_count)]
        if due_count > visible_count:
            lines.append(f"+{due_count - visible_count} more due reminder(s)")
        lines.append("Open the application to view details.")
        return "\n".join(lines)
