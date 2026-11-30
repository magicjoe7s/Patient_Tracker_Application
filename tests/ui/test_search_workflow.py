"""Headless Slice 11 census-filter controls."""

from pathlib import Path

import pytest

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.domain.enums import Acuity, AdmissionStatus, TaskCategory
from icu_patient_tracker.services.search_service import SearchView
from tests.ui.wait import wait_for


def test_live_search_and_six_derived_views_update_the_census(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        panel = runtime.window.patient_panel
        assert panel.create_patient(mrn=None, name="Quiet", species="Canine")
        assert panel.create_patient(mrn=None, name="Urgent", species="Feline")
        patient = runtime.controller.selected_patient()
        day = runtime.controller.selected_day()
        assert patient is not None and day is not None
        runtime.controller.update_day(
            acuity=Acuity.WATCHER,
            label=None,
            treatment_changes="",
            physical_examination="",
            assessment="Searchable assessment phrase",
            clinical_summary="",
        )
        runtime.controller.add_task("Review culture", category=TaskCategory.DIAGNOSTIC)

        assert panel.view_filter.count() == 6
        panel.view_filter.setCurrentIndex(panel.view_filter.findData(SearchView.PENDING_DIAGNOSTIC))
        assert wait_for(lambda: panel.model.rowCount() == 1)
        assert panel.model.rowCount() == 1
        assert str(panel.model.data(panel.model.index(0, 0))).startswith("Urgent\n")

        panel.view_filter.setCurrentIndex(panel.view_filter.findData(SearchView.CRITICAL_WATCHER))
        assert wait_for(lambda: panel.model.rowCount() == 1)
        assert panel.model.rowCount() == 1
        panel.view_filter.setCurrentIndex(panel.view_filter.findData(SearchView.ALL_ACTIVE))
        runtime.window._show_patient_search()
        dialog = runtime.window._patient_search_dialog
        assert dialog is not None
        dialog.search.setText("assessment phrase")
        assert wait_for(lambda: dialog.model.rowCount() == 1)
        assert str(dialog.model.data(dialog.model.index(0, 0))).startswith("Urgent\n")
    finally:
        runtime.shutdown()


def test_search_scope_defaults_to_active_and_can_include_all(tmp_path: Path) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        panel = runtime.window.patient_panel
        assert panel.create_patient(mrn=None, name="Archive Search Target", species="Canine")
        archived = runtime.controller.selected_patient()
        assert archived is not None
        assert runtime.controller.change_patient_status(archived.id, AdmissionStatus.DISCHARGED)
        runtime.window._show_patient_search()
        dialog = runtime.window._patient_search_dialog
        assert dialog is not None
        assert not dialog.scope_toggle.isChecked()
        assert dialog.scope_toggle.text() == "Active patients"
        dialog.search.setText("Archive Search Target")
        assert wait_for(lambda: dialog.preview.text() == "No matching patients")
        assert dialog.model.rowCount() == 0

        dialog.scope_toggle.click()
        assert dialog.scope_toggle.text() == "All patients"
        assert wait_for(lambda: dialog.model.rowCount() == 1)

        dialog.scope_toggle.click()
        assert wait_for(lambda: dialog.model.rowCount() == 0)
    finally:
        runtime.shutdown()


@pytest.mark.parametrize("source", ["formal_problem", "assessment", "sandbox"])
def test_problem_search_mode_and_patient_scope_work_together(tmp_path: Path, source: str) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(database_path=tmp_path / "tracker.sqlite3", backup_directory=tmp_path / "backups")
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        services = runtime.controller.services
        patient = services.patients.create(name="Historical case", species="Canine")
        day_id = patient.hospital_days[0].id
        if source == "formal_problem":
            services.problems.add(patient.id, day_id, title="Pancreatitis")
        elif source == "assessment":
            services.days.update(patient.id, day_id, assessment="Suspected pancreatitis")
        else:
            services.sandbox.save(patient.id, day_id, "Suspected pancreatitis")
        services.patients.create(name="Pancreatitis", species="Canine")
        runtime.window._show_patient_search()
        dialog = runtime.window._patient_search_dialog
        assert dialog is not None
        dialog.search.setText("pancreat")
        assert wait_for(lambda: dialog.model.rowCount() == 2)
        dialog.search_field.setCurrentText("Problems")
        assert wait_for(lambda: dialog.model.rowCount() == 1)
        assert dialog.selected_id() == patient.id
        services.patients.change_status(patient.id, AdmissionStatus.DISCHARGED)
        dialog.refresh()
        assert wait_for(lambda: dialog.preview.text() == "No matching patients")
        dialog.scope_toggle.click()
        assert wait_for(lambda: dialog.model.rowCount() == 1)
        assert dialog.selected_id() == patient.id
        dialog.search_field.setCurrentText("Entire chart")
        assert wait_for(lambda: dialog.model.rowCount() == 2)
    finally:
        runtime.shutdown()


def test_readmit_search_returns_existing_patient_to_active_board(tmp_path, monkeypatch):
    from datetime import datetime, timedelta

    from PySide6.QtWidgets import QDialog

    from icu_patient_tracker.dialogs.patient_search_dialog import PatientSearchDialog

    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(database_path=tmp_path / "tracker.sqlite3", backup_directory=tmp_path / "backups")
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        panel = runtime.window.patient_panel
        for status in (
            AdmissionStatus.DISCHARGED,
            AdmissionStatus.TRANSFERRED,
            AdmissionStatus.ARCHIVED,
        ):
            service = runtime.controller.services.patients
            service._now = lambda: datetime.now().astimezone() - timedelta(days=180)
            patient = service.create(name=f"Returning {status.value}", species="Canine")
            service.change_status(patient.id, status)
            original_days = tuple(day.id for day in service.get(patient.id).hospital_days)

            def choose_returning(dialog, patient=patient):
                assert dialog.scope_toggle.isChecked()
                dialog.search.setText(patient.name)
                assert wait_for(lambda: dialog.model.rowCount() == 1)
                assert dialog.selected_id() == patient.id
                assert dialog.reactivate_button.isEnabled()
                dialog.reactivate_button.click()
                assert dialog.result() == QDialog.DialogCode.Accepted
                return dialog.result()

            monkeypatch.setattr(PatientSearchDialog, "exec", choose_returning)
            panel.return_patient_button.click()
            reactivated = service.get(patient.id)
            assert reactivated.admission_status is AdmissionStatus.ADMITTED
            assert tuple(day.id for day in reactivated.hospital_days) == original_days
            assert runtime.controller.context.patient_id == patient.id
            assert panel.status_filter.currentData() == AdmissionStatus.ADMITTED
            assert panel.model.index_for(patient.id).isValid()

        # Active and deceased records cannot be reactivated through search.
        service.change_status(patient.id, AdmissionStatus.DECEASED)
        dialog = PatientSearchDialog(runtime.controller)
        dialog.scope_toggle.setChecked(True)
        dialog.results.setCurrentIndex(dialog.model.index_for(patient.id))
        assert not dialog.reactivate_button.isEnabled()
        dialog.close()
    finally:
        runtime.shutdown()


def test_id_and_name_search_and_duplicate_creation_open_existing_charts(tmp_path: Path) -> None:
    from icu_patient_tracker.dialogs.patient_search_dialog import PatientSearchDialog
    from icu_patient_tracker.domain.enums import CareMode

    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(database_path=tmp_path / "tracker.sqlite3", backup_directory=tmp_path / "backups")
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        panel = runtime.window.patient_panel
        service = runtime.controller.services.patients
        errors = []
        runtime.controller.error_raised.connect(
            lambda title, message: errors.append((title, message))
        )
        for number, status in enumerate(AdmissionStatus):
            mrn = f"00{number:04d}"
            original = service.create(
                name=f"Original {status.value}", species="Canine", mrn=mrn,
                care_mode=CareMode.ICU,
            )
            if status is not AdmissionStatus.ADMITTED:
                service.change_status(original.id, status)
            original = service.get(original.id)
            day_ids = tuple(day.id for day in original.hospital_days)

            dialog = PatientSearchDialog(runtime.controller)
            dialog.scope_toggle.setChecked(True)
            for query in (mrn, original.name):
                dialog.search.setText(query)
                assert wait_for(lambda dialog=dialog: dialog.model.rowCount() == 1)
                assert dialog.selected_id() == original.id
            dialog._activate()
            assert runtime.controller.context.patient_id == original.id
            dialog.close()

            # Even a different name, species, and mode must not overwrite this ID's chart.
            assert panel.create_patient(
                mrn=f" {mrn} ", name="New name", species="Feline", care_mode=CareMode.ER
            )
            assert runtime.controller.context.patient_id == original.id
            assert panel.model.index_for(original.id).isValid()
            unchanged = service.get(original.id)
            assert unchanged.name == original.name
            assert unchanged.species == original.species
            assert unchanged.care_mode == original.care_mode
            assert unchanged.admission_status == status
            assert tuple(day.id for day in unchanged.hospital_days) == day_ids
            assert unchanged.updated_at == original.updated_at
            assert len(service.list()) == number + 1

        assert not errors
        # Blank IDs still create distinct patients, even when names are identical.
        assert panel.create_patient(mrn=None, name="Same name", species="Canine")
        first_id = runtime.controller.context.patient_id
        assert panel.create_patient(mrn=None, name="Same name", species="Canine")
        assert runtime.controller.context.patient_id != first_id
    finally:
        runtime.shutdown()
