"""Popup review queue and nonblocking EMR checkpoint behavior."""

from datetime import timedelta

import pytest

from icu_patient_tracker.domain.enums import CareMode, ProblemStatus
from tests.ui.test_hospital_day_workflow import make_runtime


@pytest.fixture
def review_runtime(tmp_path):
    runtime = make_runtime(tmp_path)
    first = runtime.controller.selected_day()
    assert runtime.controller.add_problem("Anemia", description="Follow PCV") is not None
    assert runtime.controller.add_problem("Hypotension") is not None
    runtime.window.workspace.create_day(first.start_at + timedelta(days=1))
    runtime.application.processEvents()
    yield runtime
    runtime.shutdown()


def test_popup_review_progress_undo_and_navigation(review_runtime):
    runtime = review_runtime
    workspace, controller = runtime.window.workspace, runtime.controller
    panel = workspace.problems
    problems = controller.problems()
    assert panel.review_dialog is None
    assert panel.review_status.text() == "Problems: 2 need review"
    assert workspace.patient_summary.problem_review_status.text() == panel.review_status.text()
    workspace.patient_summary.problem_review_button.click()
    dialog = panel.review_dialog
    assert dialog.isVisible()
    assert "Bella" in dialog.context_label.text()
    assert "Hospital day 2" in dialog.context_label.text()
    assert dialog.pending_list.count() == 2
    dialog.accept_button.click()
    assert controller.problem_review_count() == 1
    assert dialog.pending_list.count() == 1
    assert dialog._selected_id == problems[1].id
    assert dialog.progress.text() == "1 remaining"
    dialog.undo_button.click()
    assert controller.problem_review_count() == 2
    assert dialog._selected_id == problems[0].id
    dialog.accept_button.click()
    dialog.accept_button.click()
    assert dialog.pending_list.count() == 0
    assert dialog.pages.currentWidget() is dialog.complete
    assert dialog.undo_button.isEnabled()
    assert panel.review_status.text() == "All carried problems reviewed"
    dialog.close_button.click()
    panel.open_review()
    assert panel.review_dialog.pending_list.count() == 0
    second = controller.selected_day()
    first = controller.selected_patient().hospital_days[0]
    assert controller.select_day(first.id)
    assert panel.review_status.text() == ""
    assert panel.review_dialog is None
    assert controller.select_day(second.id)
    assert panel.review_status.text() == "All carried problems reviewed"
    assert panel.review_dialog is None


def test_close_and_reopen_preserves_progress(review_runtime):
    panel = review_runtime.window.workspace.problems
    panel.open_review()
    panel.review_dialog.accept_button.click()
    panel.review_dialog.close_button.click()
    assert not panel.review_dialog.isVisible()
    panel.open_review()
    assert panel.review_dialog.pending_list.count() == 1
    assert panel.review_dialog.progress.text() == "1 remaining"


def test_upload_checkpoint_is_nonblocking_and_dismissal_survives_refresh(review_runtime):
    runtime = review_runtime
    workspace, controller = runtime.window.workspace, runtime.controller
    assert controller.set_emr_uploaded(True) is not None
    assert controller.selected_day().emr_uploaded
    assert not workspace.review_reminder.isHidden()
    assert workspace.review_reminder_text.text() == "2 carried problems still need review"
    workspace.review_reminder_dismiss.click()
    workspace.refresh()
    assert workspace.review_reminder.isHidden()
    assert controller.set_emr_uploaded(True) is not None
    assert workspace.review_reminder.isHidden()
    assert controller.set_emr_uploaded(False) is not None
    assert controller.set_emr_uploaded(True) is not None
    assert not workspace.review_reminder.isHidden()
    for problem in controller.problems():
        assert controller.set_problem_reviewed(problem.id, True) is not None
    runtime.application.processEvents()
    workspace.problems.refresh()
    assert workspace.review_reminder.isHidden()


def test_review_edit_confirms_and_cancel_does_not(review_runtime):
    runtime = review_runtime
    controller, panel = runtime.controller, runtime.window.workspace.problems
    problem = controller.problems()[0]
    panel.open_review()
    dialog = panel.review_dialog
    dialog.edit_button.click()
    dialog.title.setText("Discard this")
    dialog.cancel_button.click()
    assert controller.problem_review_count() == 2
    assert controller.problems()[0].title == problem.title
    dialog.edit_button.click()
    dialog.title.setText("")
    dialog.save_button.click()
    assert controller.problem_review_count() == 2
    assert dialog.message.text() == "Problem title is required."
    dialog.title.setText("Anemia improving")
    dialog.description.setPlainText("Repeat PCV")
    dialog.save_button.click()
    assert controller.problems()[0].title == "Anemia improving"
    assert controller.problems()[0].relevance_reviewed_at is not None
    assert controller.problem_review_count() == 1
    assert dialog.pending_list.count() == 1
    dialog.undo_button.click()
    assert controller.problems()[0].title == problem.title
    assert controller.problems()[0].description == problem.description
    assert controller.problem_review_count() == 2


def test_resolve_reopen_and_er_exclusion(review_runtime):
    runtime = review_runtime
    controller, panel = runtime.controller, runtime.window.workspace.problems
    panel.open_review()
    dialog = panel.review_dialog
    dialog.resolve_button.click()
    assert controller.problem_review_count() == 1
    assert dialog.pending_list.count() == 1
    assert controller.problems()[0].status is ProblemStatus.RESOLVED
    dialog.undo_button.click()
    assert controller.problem_review_count() == 2
    assert controller.problems()[0].status is ProblemStatus.ACTIVE
    assert controller.change_patient_care_mode(CareMode.ER) is not None
    panel.refresh()
    assert panel.review_status.text() == ""
    assert panel.review_button.isHidden()
    assert panel.review_dialog is None


def test_failed_flush_does_not_confirm_or_resolve(review_runtime, monkeypatch):
    controller = review_runtime.controller
    panel = review_runtime.window.workspace.problems
    panel.open_review()
    dialog = panel.review_dialog
    monkeypatch.setattr(controller, "flush_pending", lambda: False)
    dialog.accept_button.click()
    dialog.resolve_button.click()
    assert controller.problem_review_count() == 2
    assert dialog.pending_list.count() == 2
    assert controller.problems()[0].status is ProblemStatus.ACTIVE


def test_pending_selection_and_escape_cancel_edit(review_runtime):
    panel = review_runtime.window.workspace.problems
    panel.open_review()
    dialog = panel.review_dialog
    problems = review_runtime.controller.problems()
    dialog.pending_list.setCurrentRow(1)
    assert dialog._selected_id == problems[1].id
    dialog.edit_button.click()
    dialog.title.setText("Unsaved")
    panel.refresh()
    assert dialog.title.text() == "Unsaved"
    dialog.reject()
    assert not dialog._editing
    assert dialog.isVisible()
    dialog.accept_button.click()
    assert dialog._selected_id == problems[0].id


@pytest.mark.parametrize("action", ["accept", "resolve", "edit"])
def test_failed_save_keeps_problem_pending(review_runtime, monkeypatch, action):
    controller = review_runtime.controller
    panel = review_runtime.window.workspace.problems
    panel.open_review()
    dialog = panel.review_dialog
    selected = dialog._selected_id
    method = {
        "accept": "set_problem_reviewed",
        "resolve": "set_problem_status",
        "edit": "update_problem",
    }[action]
    monkeypatch.setattr(controller, method, lambda *args, **kwargs: None)
    if action == "edit":
        dialog.edit_button.click()
        dialog.title.setText("Keep this draft")
        dialog.save_button.click()
        assert dialog.title.text() == "Keep this draft"
        assert dialog._editing
    else:
        getattr(dialog, f"{action}_button").click()
    assert dialog._selected_id == selected
    assert dialog.pending_list.count() == 2
    assert controller.problem_review_count() == 2
    assert not dialog.undo_button.isEnabled()
    assert "could not be saved" in dialog.message.text()


def test_rounds_opens_review_for_bound_day_instead_of_latest(review_runtime, monkeypatch):
    runtime = review_runtime
    controller = runtime.controller
    bound_day = controller.selected_day()
    runtime.window.workspace.create_day(bound_day.start_at + timedelta(days=1))
    rounds = runtime.window.rounds_workspace
    patient = controller.selected_patient()
    rounds._patient_id = patient.id
    monkeypatch.setattr(rounds, "_current_loaded", lambda: (patient, bound_day))
    rounds._open_section("problems")
    assert controller.context.hospital_day_id == bound_day.id
    assert runtime.window.workspace.tabs.currentWidget() is runtime.window.workspace.problems
    assert runtime.window.workspace.problems.review_dialog.isVisible()


def test_copy_daily_soap_also_shows_checkpoint(review_runtime):
    runtime = review_runtime
    workspace = runtime.window.workspace
    workspace.soap.refresh()
    assert runtime.controller.copy_soap()
    assert runtime.controller.selected_day().emr_uploaded
    assert not workspace.review_reminder.isHidden()
    workspace.review_reminder_dismiss.click()
    assert runtime.controller.copy_soap()
    assert workspace.review_reminder.isHidden()
