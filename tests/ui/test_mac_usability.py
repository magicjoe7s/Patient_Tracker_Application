"""Mac-only sidebar and device entry, with unchanged Windows presentation.

Ported from v0.1.5 onto the redesigned sidebar and single-form device entry. The compact
diagnostics view v0.1.5 added on Mac is now the "Diagnostic tests" box on every platform.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog

from icu_patient_tracker.app.bootstrap import ApplicationRuntime, create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.dialogs.device_entry_dialog import DeviceEntryDialog
from icu_patient_tracker.ui import main_window, models
from icu_patient_tracker.widgets import instrumentation_panel, patient_panel


def make_runtime(tmp_path: Path, monkeypatch, platform: str = "darwin") -> ApplicationRuntime:
    for module in (instrumentation_panel, patient_panel, main_window, models):
        monkeypatch.setattr(module, "sys", SimpleNamespace(platform=platform))
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(AppConfig(
        database_path=tmp_path / "tracker.sqlite3",
        backup_directory=tmp_path / "backups",
        autosave_debounce_seconds=0.5,
    ))
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    runtime.controller.error_raised.disconnect()
    assert runtime.window.patient_panel.create_patient(
        mrn=None, name="Synthetic patient with a very long name", species="Canine"
    )
    return runtime


def answer_device_form(monkeypatch, fill: Callable[[DeviceEntryDialog], None]) -> list:
    """Replace the modal form with ``fill``, which types into it and presses Save."""
    shown: list[DeviceEntryDialog] = []

    def run(dialog: DeviceEntryDialog) -> QDialog.DialogCode:
        shown.append(dialog)
        fill(dialog)
        return (
            QDialog.DialogCode.Accepted if dialog.entry is not None
            else QDialog.DialogCode.Rejected
        )

    monkeypatch.setattr(DeviceEntryDialog, "exec", run)
    return shown


DEVICE_LABELS = [choice.label for choice in instrumentation_panel._DEVICE_CHOICES]


@pytest.mark.parametrize("label", DEVICE_LABELS)
def test_mac_device_form_accepts_blank_details(tmp_path, monkeypatch, label):
    runtime = make_runtime(tmp_path, monkeypatch)
    shown = answer_device_form(monkeypatch, lambda dialog: dialog._submit())
    try:
        panel = runtime.window.workspace.instrumentation
        panel.checkboxes[label].setChecked(True)
        assert shown[0].placed_input.text() == ""
        devices = runtime.controller.devices()
        assert len(devices) == 1
        assert devices[0].placed_at is None
        assert devices[0].size is None
        panel.refresh(force=True)
        assert panel.checkboxes[label].isChecked()
        assert "placed" not in panel.editor.toPlainText()
        assert "None" not in panel.editor.toPlainText()
        runtime.controller.create_day(datetime.now(UTC) + timedelta(days=1))
        carried = runtime.controller.devices()[0]
        assert carried.placed_at is None
        panel.checkboxes[label].setChecked(False)
        assert runtime.controller.devices()[0].id == carried.id
        assert runtime.controller.devices()[0].removed_at is not None
    finally:
        runtime.shutdown()


def test_cancelled_device_form_never_creates_partial_record(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch)

    def cancel(dialog: DeviceEntryDialog) -> None:
        dialog.size_input.setText("20ga")
        dialog.location_input.setText("cephalic")

    answer_device_form(monkeypatch, cancel)
    try:
        panel = runtime.window.workspace.instrumentation
        panel.checkboxes["Peripheral IVC"].setChecked(True)
        assert runtime.controller.devices() == ()
        assert not panel.checkboxes["Peripheral IVC"].isChecked()
    finally:
        runtime.shutdown()


def test_mac_invalid_date_is_rejected_but_partial_details_save(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch)
    errors: list[str] = []

    def fill(dialog: DeviceEntryDialog) -> None:
        dialog.size_input.setText("20ga")
        dialog.placed_input.setText("bad-date")
        dialog._submit()
        assert dialog.entry is None
        errors.append(dialog.error.text())
        dialog.placed_input.setText("10-19")
        dialog._submit()

    answer_device_form(monkeypatch, fill)
    try:
        panel = runtime.window.workspace.instrumentation
        panel.checkboxes["Peripheral IVC"].setChecked(True)
        assert errors == ["Enter the date as MM-DD."]
        device = runtime.controller.devices()[0]
        assert device.size == "20ga"
        assert device.anatomical_location == ""
        assert device.placed_at is not None
        assert device.placed_at.date() == date(date.today().year, 10, 19)
    finally:
        runtime.shutdown()


def test_windows_keeps_location_and_date_requirements(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch, "win32")
    shown = answer_device_form(monkeypatch, lambda dialog: dialog._submit())
    try:
        panel = runtime.window.workspace.instrumentation
        panel.checkboxes["Peripheral IVC"].setChecked(True)
        assert shown[0].placed_input.text() == date.today().strftime("%m-%d")
        assert shown[0].error.text() == "Enter a location."
        assert runtime.controller.devices() == ()
        assert not panel.checkboxes["Peripheral IVC"].isChecked()
    finally:
        runtime.shutdown()


def test_chart_diagnostics_box_shares_document_save_recovery_and_context(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch)
    try:
        chart = runtime.window.workspace.charting
        box = chart.diagnostic_summary
        assert box.document() is chart.diagnostics.document()
        box.setPlainText("CBC: mild anemia")
        assert chart.diagnostics.toPlainText() == "CBC: mild anemia"
        assert chart.recovery_values()["clinical_summary"] == "CBC: mild anemia"
        assert runtime.controller.context.is_dirty
        assert runtime.controller.flush_pending()
        assert "mild anemia" in runtime.controller.diagnostic_text(
            runtime.controller.context.patient_id, runtime.controller.context.hospital_day_id
        )
        first_id = runtime.controller.context.patient_id
        runtime.window.show()
        box.setFocus()
        QApplication.processEvents()
        box.setPlainText("CBC: unsaved edit")
        chart.refresh_diagnostic_results()
        assert box.toPlainText() == "CBC: unsaved edit"
        assert chart.save()
        runtime.window.patient_panel.create_patient(
            mrn=None, name="Second synthetic patient", species="Feline"
        )
        assert box.toPlainText() == ""
        runtime.controller.select_patient(first_id)
        assert "unsaved edit" in box.toPlainText()
        values = chart.recovery_values()
        box.clear()
        chart.apply_recovery(values)
        assert "unsaved edit" in box.toPlainText()
    finally:
        runtime.shutdown()


def test_mac_sidebar_can_shrink_and_remembers_width(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch)
    try:
        window = runtime.window
        panel = window.patient_panel
        assert panel.minimumWidth() == 150
        assert panel.new_button.text() == "New"
        assert panel.new_button.toolTip() == "New Patient"
        assert panel.home_button.isHidden() and panel.death_button.isHidden()
        assert panel.patient_actions_button.menu() is None  # no arrow clipping the label
        assert panel.rounds_button.minimumWidth() >= 56
        window.show()
        QApplication.processEvents()
        window._splitter.setSizes([150, 18, 1100])
        QApplication.processEvents()
        assert panel.width() <= 155
        width = panel.width()
        window._toggle_sidebar()
        window._toggle_sidebar()
        QApplication.processEvents()
        assert abs(panel.width() - width) <= 5
        # Explicit Qt elision retains the full patient text for hover.
        assert panel.list_view.textElideMode() == Qt.TextElideMode.ElideRight
        tooltip = panel.model.data(panel.model.index(0, 0), Qt.ItemDataRole.ToolTipRole)
        assert "Synthetic patient with a very long name" in tooltip
    finally:
        runtime.shutdown()
    config = ConfigManager(tmp_path / "config.json").load()
    assert config.user_preferences["splitter_sizes"][0] <= 155


def test_windows_sidebar_is_unchanged(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch, "win32")
    try:
        panel = runtime.window.patient_panel
        assert panel.minimumWidth() == 220
        assert panel.new_button.text() == "New Patient"
        assert not panel.home_button.isHidden()
        assert not hasattr(panel, "patient_actions_button")
    finally:
        runtime.shutdown()
