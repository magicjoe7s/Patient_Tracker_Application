"""Changing context must wait for edits queued while an earlier save is running."""

from datetime import timedelta
from threading import Event, Thread, Timer

import pytest

from icu_patient_tracker.persistence.autosave import AutosaveController
from icu_patient_tracker.services.autosave_coordinator import AutosaveCoordinator
from tests.ui.test_panels import make_selected_runtime


def test_patient_switch_drains_edits_queued_during_save(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        first_id = controller.context.patient_id
        other = controller.services.patients.create(name="Other", species="Feline")
        saved_to = []

        def save_latest():
            saved_to.append(controller.context.patient_id)
            controller.services.patients.update_summary(
                controller.context.patient_id, one_line_summary="Latest edit"
            )

        def save_earlier():
            controller.services.patients.update_summary(
                controller.context.patient_id, one_line_summary="Earlier edit"
            )
            controller.mark_editor_dirty("handoff-test", save_latest)

        controller.mark_editor_dirty("handoff-test", save_earlier)
        assert controller.select_patient(other.id)
        assert not controller.has_pending_editor("handoff-test")
        assert saved_to == [first_id]
        assert controller.services.patients.get(first_id).one_line_summary == "Latest edit"
        assert controller.services.patients.get(other.id).one_line_summary == ""
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("scheduled", [True, False])
def test_day_switch_drains_new_revision_before_changing_day(tmp_path, scheduled):
    runtime = make_selected_runtime(tmp_path)
    try:
        controller = runtime.controller
        if not scheduled:
            controller._autosave = None
        first_day = controller.selected_day()
        second = controller.services.days.create(
            controller.context.patient_id, start_at=first_day.start_at + timedelta(days=1)
        )
        saved_days = []

        def latest():
            saved_days.append(controller.context.hospital_day_id)

        def earlier():
            controller.mark_editor_dirty("handoff-test", latest)

        controller.mark_editor_dirty("handoff-test", earlier)
        assert controller.select_day(second.id)
        assert saved_days == [first_day.id]
        assert not controller.context.is_dirty
    finally:
        runtime.shutdown()


def test_continually_changing_draft_blocks_handoff_without_losing_pending_edit(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    controller = runtime.controller
    try:
        first_id = controller.context.patient_id
        other = controller.services.patients.create(name="Other", species="Feline")
        saves = []
        errors = []
        controller.error_raised.connect(lambda *args: errors.append(args))

        def keep_editing():
            saves.append(controller.context.patient_id)
            controller.mark_editor_dirty("handoff-test", keep_editing)

        controller.mark_editor_dirty("handoff-test", keep_editing)
        assert not controller.select_patient(other.id)
        assert controller.context.patient_id == first_id
        assert controller.has_pending_editor("handoff-test")
        assert len(saves) == 8 and set(saves) == {first_id}
        assert errors and "remain pending" in errors[-1][1]
        # Once editing settles, an explicit save can drain and navigation succeeds.
        controller.mark_editor_dirty("handoff-test", lambda: None)
        assert controller.select_patient(other.id)
        assert not controller.has_pending_editor("handoff-test")
    finally:
        controller.mark_editor_dirty("handoff-test", lambda: None)
        runtime.shutdown()


def test_flush_waits_for_running_save_even_after_pending_queue_is_cleared(tmp_path):
    runtime = make_selected_runtime(tmp_path)
    committed = Event()
    released = Event()
    finished = Event()
    worker = None
    try:
        controller = runtime.controller

        def operation():
            controller.commit_pending()
            committed.set()
            assert released.wait(5)
            finished.set()

        autosave = AutosaveCoordinator(AutosaveController(operation))
        controller._autosave = autosave
        controller.mark_editor_dirty("handoff-test", lambda: None)
        worker = Thread(target=autosave.save_now)
        worker.start()
        assert committed.wait(5)
        assert not controller.has_pending_editor("handoff-test")
        release_timer = Timer(0.05, released.set)
        release_timer.start()
        assert controller.flush_pending()
        assert finished.is_set()
        release_timer.join()
    finally:
        released.set()
        if worker is not None:
            worker.join(5)
        runtime.shutdown()
