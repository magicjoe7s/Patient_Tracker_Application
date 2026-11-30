"""Focused guided-rounds UI behavior."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.domain.enums import RoundShiftType


def make_runtime(tmp_path: Path):
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(
            database_path=tmp_path / "tracker.sqlite3",
            backup_directory=tmp_path / "backups",
        )
    )
    return create_runtime(["icu-patient-tracker"], config_path)


def test_rounds_widget_shows_census_and_escape_preserves_typed_note(tmp_path: Path) -> None:
    runtime = make_runtime(tmp_path)
    try:
        patient = runtime.controller.services.patients.create(name="Bella", species="Canine")
        shift_id = runtime.controller.services.rounds.start(RoundShiftType.OVERNIGHT)
        workspace = runtime.window.rounds_workspace
        runtime.window.show()
        workspace.begin(shift_id, RoundShiftType.OVERNIGHT)
        runtime.window._central_stack.setCurrentWidget(workspace)
        runtime.application.processEvents()

        assert workspace.model.rowCount() == 1
        assert "0/1 reviewed" in workspace.progress.text()
        assert workspace.patient_header.text().startswith("Bella")
        assert workspace.recheck.currentText() == "60 minutes"

        exited = []
        workspace.exit_requested.connect(lambda: exited.append(True))
        workspace.note_entry.setFocus()
        QTest.keyClicks(workspace.note_entry, "Urine output improved")
        QTest.keyClick(workspace.note_entry, Qt.Key.Key_Escape)
        runtime.application.processEvents()

        loaded = runtime.controller.services.patients.get(patient.id)
        assert loaded.round_reviews[0].notes[0].text == "Urine output improved"
        assert exited == [True]
    finally:
        runtime.shutdown()
