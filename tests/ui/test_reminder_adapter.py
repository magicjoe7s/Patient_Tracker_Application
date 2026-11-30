"""Headless Qt adapter tests for privacy, polling, and digest cadence."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from icu_patient_tracker.domain.enums import ClinicalPriority, TaskCategory
from icu_patient_tracker.domain.reminder import Reminder
from icu_patient_tracker.services.reminder_service import DigestEntry, HourlyDigest
from icu_patient_tracker.ui.reminder_adapter import QtReminderAdapter


class FakeSink:
    def __init__(self) -> None:
        self.messages: list[tuple[str, str]] = []

    def show(self, title: str, message: str) -> bool:
        self.messages.append((title, message))
        return True


class FakeReminderService:
    def __init__(self, due: tuple[Reminder, ...], digest: HourlyDigest) -> None:
        self._due = due
        self._digest = digest
        self.shown: list[tuple[object, ...]] = []

    def due(self) -> tuple[Reminder, ...]:
        due, self._due = self._due, ()
        return due

    def mark_shown(self, reminder_ids) -> None:
        self.shown.append(tuple(reminder_ids))

    def hourly_digest(self) -> HourlyDigest:
        return self._digest


def test_empty_hour_is_silent_and_next_hour_can_show_new_work() -> None:
    clock = [datetime(2026, 7, 20, 10, tzinfo=UTC)]
    service = FakeReminderService((), HourlyDigest(clock[0], (), (), (), (), 0, 0))
    adapter = QtReminderAdapter(
        service, notification_sink=FakeSink(), now=lambda: clock[0],
    )  # type: ignore[arg-type]
    received: list[HourlyDigest] = []
    adapter.digest_ready.connect(received.append)
    adapter.poll()
    adapter.poll()
    assert received == []

    entry = DigestEntry(
        uuid4(), "Bella", 1, uuid4(), "Recheck", TaskCategory.CLINICAL,
        ClinicalPriority.ROUTINE,
    )
    clock[0] += timedelta(hours=1)
    service._digest = HourlyDigest(clock[0], (), (), (), (), 1, 0, open_todos=(entry,))
    adapter.poll()
    adapter.poll()
    assert received == [service._digest]

    clock[0] += timedelta(hours=1)
    service._digest = HourlyDigest(clock[0], (), (), (), (), 0, 0)
    adapter.poll()
    assert len(received) == 1


def test_snoozed_popup_stays_hidden_if_work_was_completed() -> None:
    clock = [datetime(2026, 7, 20, 10, tzinfo=UTC)]
    entry = DigestEntry(
        uuid4(), "Bella", 1, uuid4(), "Recheck", TaskCategory.CLINICAL,
        ClinicalPriority.ROUTINE,
    )
    digest = HourlyDigest(clock[0], (), (), (), (), 1, 0, open_todos=(entry,))
    service = FakeReminderService((), digest)
    adapter = QtReminderAdapter(
        service, notification_sink=FakeSink(), now=lambda: clock[0],
    )  # type: ignore[arg-type]
    received: list[HourlyDigest] = []
    adapter.digest_ready.connect(received.append)
    adapter.poll()
    adapter.snooze_digest()
    clock[0] += timedelta(minutes=5)
    service._digest = HourlyDigest(clock[0], (), (), (), (), 0, 0)
    adapter.poll()
    adapter.poll()
    assert received == [digest]


def test_empty_housekeeping_reminder_keeps_its_scheduled_popup() -> None:
    now = datetime(2026, 7, 20, 13, tzinfo=UTC)
    digest = HourlyDigest(now, (), (), (), (), 0, 0, is_housekeeping=True)
    service = FakeReminderService((), digest)
    adapter = QtReminderAdapter(
        service, notification_sink=FakeSink(), now=lambda: now,
    )  # type: ignore[arg-type]
    received: list[HourlyDigest] = []
    adapter.digest_ready.connect(received.append)
    adapter.poll()
    adapter.poll()
    assert received == [digest]


def test_counts_without_listed_work_do_not_pop_up() -> None:
    # Open counts include non-admitted patients the popup never lists.
    now = datetime(2026, 7, 20, 10, tzinfo=UTC)
    digest = HourlyDigest(now, (), (), (), (), 3, 2)
    assert not digest.has_content
    service = FakeReminderService((), digest)
    adapter = QtReminderAdapter(
        service, notification_sink=FakeSink(), now=lambda: now,
    )  # type: ignore[arg-type]
    received: list[HourlyDigest] = []
    adapter.digest_ready.connect(received.append)
    adapter.poll()
    assert received == []


@pytest.mark.parametrize(("local_hour", "expected"), [(9, 1), (21, 1), (10, 0)])
def test_mid_hour_startup_still_shows_housekeeping(local_hour: int, expected: int) -> None:
    now = datetime(2026, 7, 20, local_hour, 4).astimezone()
    digest = HourlyDigest(
        now, (), (), (), (), 0, 0, is_housekeeping=local_hour in {9, 21}
    )
    service = FakeReminderService((), digest)
    adapter = QtReminderAdapter(
        service, notification_sink=FakeSink(), now=lambda: now,
    )  # type: ignore[arg-type]
    received: list[HourlyDigest] = []
    adapter.digest_ready.connect(received.append)
    adapter.poll()
    adapter.poll()
    assert len(received) == expected


def test_failed_digest_is_retried_on_next_poll() -> None:
    clock = [datetime(2026, 7, 20, 10, tzinfo=UTC)]
    entry = DigestEntry(
        uuid4(), "Bella", 1, uuid4(), "Recheck", TaskCategory.CLINICAL,
        ClinicalPriority.ROUTINE,
    )
    digest = HourlyDigest(clock[0], (), (), (), (), 1, 0, open_todos=(entry,))
    service = FakeReminderService((), digest)
    failures = [RuntimeError("database is locked")]
    original = service.hourly_digest

    def flaky() -> HourlyDigest:
        if failures:
            raise failures.pop()
        return original()

    service.hourly_digest = flaky  # type: ignore[method-assign]
    adapter = QtReminderAdapter(
        service, notification_sink=FakeSink(), now=lambda: clock[0],
    )  # type: ignore[arg-type]
    received: list[HourlyDigest] = []
    adapter.digest_ready.connect(received.append)
    adapter.poll()
    assert received == []
    clock[0] += timedelta(minutes=1)
    adapter.poll()
    assert received == [digest]


def test_adapter_limits_privacy_safe_alert_and_marks_displayed_reminders() -> None:
    now = datetime(2026, 7, 20, 10, tzinfo=UTC)
    patient_id = uuid4()
    reminders = tuple(
        Reminder(uuid4(), patient_id, uuid4(), now, f"Sensitive task {index}") for index in range(5)
    )
    digest = HourlyDigest(now, (), (), (), (), 0, 0)
    service = FakeReminderService(reminders, digest)
    sink = FakeSink()
    adapter = QtReminderAdapter(service, notification_sink=sink, now=lambda: now)  # type: ignore[arg-type]

    adapter.poll()

    assert service.shown == [tuple(reminder.id for reminder in reminders)]
    body = sink.messages[0][1]
    assert body.count("A scheduled reminder is due.") == 3
    assert "+2 more" in body
    assert "Sensitive" not in body


@pytest.mark.parametrize("is_housekeeping", [False, True])
def test_hourly_digest_emits_once_and_reappears_after_five_minute_snooze(
    is_housekeeping: bool,
) -> None:
    clock = [datetime(2026, 7, 20, 10, tzinfo=UTC)]
    entry = DigestEntry(
        patient_id=uuid4(),
        patient_name="Bella",
        day_number=2,
        task_id=uuid4(),
        title="Recheck",
        category=TaskCategory.HOUSEKEEPING if is_housekeeping else TaskCategory.CLINICAL,
        priority=ClinicalPriority.URGENT,
    )
    digest = (
        HourlyDigest(
            clock[0], (), (), (), (), 0, 0, housekeeping=(entry,), is_housekeeping=True
        )
        if is_housekeeping
        else HourlyDigest(clock[0], (entry,), (), (), (entry,), 1, 0)
    )
    service = FakeReminderService((), digest)
    adapter = QtReminderAdapter(
        service,
        notification_sink=FakeSink(),
        now=lambda: clock[0],  # type: ignore[arg-type]
    )
    received: list[HourlyDigest] = []
    adapter.digest_ready.connect(received.append)

    adapter.poll()
    adapter.poll()
    assert received == [digest]

    adapter.snooze_digest()
    clock[0] += timedelta(minutes=4)
    adapter.poll()
    assert received == [digest]
    clock[0] += timedelta(minutes=1)
    adapter.poll()
    assert received == [digest, digest]
