from pathlib import Path

from icu_patient_tracker.app.account_profile import (
    apply_pending_profile_reset,
    request_profile_reset,
)
from icu_patient_tracker.app.config import AppConfig


def test_pending_profile_reset_archives_clinical_state_without_deleting_it(tmp_path: Path):
    database = tmp_path / "patient_tracker.sqlite3"
    database.write_text("database", encoding="utf-8")
    recovery = tmp_path / "recovery.json"
    recovery.write_text("recovery", encoding="utf-8")
    connection = tmp_path / "sync_connection.json"
    connection.write_text("connection", encoding="utf-8")
    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "one.sqlite3").write_text("backup", encoding="utf-8")
    config = AppConfig(database_path=database, backup_directory=backups)

    request_profile_reset(tmp_path)
    archive = apply_pending_profile_reset(tmp_path, config)

    assert archive is not None
    assert (archive / database.name).read_text(encoding="utf-8") == "database"
    assert (archive / recovery.name).read_text(encoding="utf-8") == "recovery"
    assert (archive / connection.name).read_text(encoding="utf-8") == "connection"
    assert (archive / backups.name / "one.sqlite3").exists()
    assert not database.exists()
