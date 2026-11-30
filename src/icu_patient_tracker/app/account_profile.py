"""Recoverable local-profile reset used before account enrollment."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from icu_patient_tracker.app.config import AppConfig

RESET_MARKER = "pending_account_profile_reset.json"


def request_profile_reset(data_directory: Path) -> None:
    marker = data_directory / RESET_MARKER
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(json.dumps({"requested": True}), encoding="utf-8")
    temporary.replace(marker)


def apply_pending_profile_reset(data_directory: Path, config: AppConfig) -> Path | None:
    """Archive clinical local state on the next launch; never delete it."""
    marker = data_directory / RESET_MARKER
    if not marker.exists():
        return None
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    archive = data_directory / "archived-profiles" / stamp
    archive.mkdir(parents=True, exist_ok=False)

    candidates = [
        config.database_path,
        Path(str(config.database_path) + "-wal"),
        Path(str(config.database_path) + "-shm"),
        config.backup_directory,
        data_directory / "recovery.json",
        data_directory / "sync_connection.json",
    ]
    for source in candidates:
        if not source.exists():
            continue
        target = archive / source.name
        if source.resolve() == archive.resolve() or archive.resolve() in source.resolve().parents:
            continue
        shutil.move(str(source), str(target))
    marker.unlink()
    return archive
