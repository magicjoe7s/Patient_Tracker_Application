"""Interactive hourly digest checklist tests."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from icu_patient_tracker.dialogs.reminder_digest_dialog import ReminderDigestDialog
from icu_patient_tracker.domain.enums import ClinicalPriority, TaskCategory
from icu_patient_tracker.services.reminder_service import DigestEntry, HourlyDigest


def test_checking_digest_item_emits_task_identity() -> None:
    application = QApplication.instance() or QApplication([])
    entry = DigestEntry(
        patient_id=uuid4(),
        patient_name="Bella",
        day_number=2,
        task_id=uuid4(),
        title="Recheck perfusion",
        category=TaskCategory.CLINICAL,
        priority=ClinicalPriority.ROUTINE,
    )
    digest = HourlyDigest(
        datetime(2026, 7, 20, 21, tzinfo=UTC),
        (),
        (),
        (),
        (),
        1,
        0,
        open_todos=(entry,),
    )
    dialog = ReminderDigestDialog(digest)
    assert dialog.parent() is None
    assert dialog.windowFlags() & Qt.WindowType.WindowStaysOnTopHint
    patient_group = dialog.content.topLevelItem(0)
    assert patient_group.text(0) == "Bella"
    task_item = patient_group.child(0)
    received: list[tuple[object, object]] = []
    dialog.task_completed.connect(
        lambda patient_id, task_id: received.append((patient_id, task_id))
    )

    task_item.setCheckState(0, Qt.CheckState.Checked)
    application.processEvents()

    assert received == [(entry.patient_id, entry.task_id)]
    assert not bool(task_item.flags() & Qt.ItemFlag.ItemIsEnabled)
    assert dialog.progress.text() == "0 remaining    1 completed"

    dialog.grouping.setCurrentIndex(dialog.grouping.findData("task_type"))
    task_type_group = dialog.content.topLevelItem(0)
    assert task_type_group.text(0) == "To Do"
    regrouped_task = task_type_group.child(0)
    assert regrouped_task.checkState(0) is Qt.CheckState.Checked
    assert not bool(regrouped_task.flags() & Qt.ItemFlag.ItemIsEnabled)
    dialog.close()


@pytest.mark.parametrize("has_tasks", [False, True])
def test_housekeeping_popup_has_its_own_title_summary_and_checklist(has_tasks: bool) -> None:
    application = QApplication.instance() or QApplication([])
    entry = DigestEntry(
        uuid4(), "Bella", 1, uuid4(), "Round off patient",
        TaskCategory.HOUSEKEEPING, ClinicalPriority.ROUTINE,
    )
    digest = HourlyDigest(
        datetime(2026, 7, 20, 13, tzinfo=UTC), (), (), (), (), 0, 0,
        housekeeping=(entry,) if has_tasks else (), is_housekeeping=True,
    )
    dialog = ReminderDigestDialog(digest)
    assert dialog.windowTitle() == "Housekeeping reminder"
    assert "diagnostics" not in dialog.summary.text()
    if has_tasks:
        assert dialog.summary.text() == "Open housekeeping tasks: 1"
        item = dialog.content.topLevelItem(0).child(0)
        assert "Round off patient" in item.text(0)
        completed: list[tuple[object, object]] = []
        dialog.task_completed.connect(lambda patient, task: completed.append((patient, task)))
        item.setCheckState(0, Qt.CheckState.Checked)
        application.processEvents()
        assert completed == [(entry.patient_id, entry.task_id)]
        assert not dialog._empty_close_timer.isActive()
    else:
        assert "No housekeeping tasks pending" in dialog.summary.text()
        assert dialog._empty_close_timer.isActive()
        assert not dialog.snooze_button.isEnabled()
    dialog.close()


def test_digest_can_nest_tasks_by_patient_or_task_type() -> None:
    application = QApplication.instance() or QApplication([])
    bella_id = uuid4()
    milo_id = uuid4()
    entries = (
        DigestEntry(
            bella_id,
            "Bella",
            1,
            uuid4(),
            "Recheck perfusion",
            TaskCategory.CLINICAL,
            ClinicalPriority.ROUTINE,
        ),
        DigestEntry(
            bella_id,
            "Bella",
            1,
            uuid4(),
            "CBC",
            TaskCategory.DIAGNOSTIC,
            ClinicalPriority.ROUTINE,
        ),
        DigestEntry(
            milo_id,
            "Milo",
            2,
            uuid4(),
            "Lung scan",
            TaskCategory.POCUS,
            ClinicalPriority.URGENT,
        ),
    )
    digest = HourlyDigest(
        datetime(2026, 7, 20, 21, tzinfo=UTC),
        (),
        (entries[1],),
        (),
        (),
        2,
        1,
        open_todos=(entries[0], entries[2]),
    )
    dialog = ReminderDigestDialog(digest)

    assert dialog.content.topLevelItemCount() == 2
    assert dialog.content.topLevelItem(0).text(0) == "Bella"
    assert dialog.content.topLevelItem(0).childCount() == 2
    assert dialog.content.topLevelItem(1).text(0) == "Milo"

    dialog.grouping.setCurrentIndex(dialog.grouping.findData("task_type"))
    application.processEvents()

    assert dialog.content.topLevelItemCount() == 3
    assert {
        dialog.content.topLevelItem(index).text(0)
        for index in range(dialog.content.topLevelItemCount())
    } == {"Diagnostics", "POCUS", "To Do"}
    dialog.close()
