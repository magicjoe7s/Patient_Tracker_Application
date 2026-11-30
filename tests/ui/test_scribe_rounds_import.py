"""Scribe rounds paste, review, import, and history UI behavior."""

from pathlib import Path

from icu_patient_tracker.app.bootstrap import create_runtime
from icu_patient_tracker.app.config import AppConfig, ConfigManager
from icu_patient_tracker.dialogs.scribe_rounds_import_dialog import ScribeRoundsImportDialog

SOURCE = """ROUNDS — AUG 27

UNASSIGNED

• Bella — Watcher
  Status: Improving
  Plan: Recheck PCV; Call owner
  Updates: Eating
• Name Only
"""


def test_exact_paste_is_locked_reviewed_imported_and_shown_in_rounds_tab(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.json"
    ConfigManager(config_path).save(
        AppConfig(database_path=tmp_path / "tracker.sqlite3", backup_directory=tmp_path / "backups")
    )
    runtime = create_runtime(["icu-patient-tracker"], config_path)
    try:
        patient = runtime.controller.create_patient(name="Bella", species="Canine")
        assert patient is not None
        assert runtime.controller.select_patient(patient.id)
        dialog = ScribeRoundsImportDialog(runtime.controller)
        dialog.source.setPlainText(SOURCE)

        dialog._analyze()

        assert dialog.source.isReadOnly()
        assert dialog.matches.rowCount() == 2
        assert dialog.matches.cellWidget(0, 3).currentData() == patient.id
        assert not dialog.matches.item(1, 0).checkState().value
        dialog._selected_plans[0] = {"Call owner"}

        dialog._import()
        runtime.application.processEvents()

        stored = runtime.controller.services.patients.get(patient.id)
        assert [task.title for task in stored.hospital_days[0].tasks] == ["Call owner"]
        assert runtime.controller.context.patient_id == patient.id
        imported_history = runtime.controller.selected_scribe_rounds()
        assert len(imported_history) == 1
        assert imported_history[0].entries[0].matched_patient_id == patient.id
        panel = runtime.window.workspace.scribe_rounds
        panel.refresh()
        assert panel.history.count() == 1
        assert "## Bella" in panel.patient_markdown.toPlainText()
        assert panel.original_source.toPlainText() == SOURCE.strip()
    finally:
        runtime.shutdown()
