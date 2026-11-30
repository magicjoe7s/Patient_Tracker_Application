"""Persistence contract for immutable scribe-rounds imports."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from icu_patient_tracker.domain.scribe_rounds import ScribeRoundsImport


class ScribeRoundsRepository(Protocol):
    def add(self, imported: ScribeRoundsImport) -> None: ...

    def hash_exists(self, source_hash: str) -> bool: ...

    def list_for_patient(self, patient_id: UUID) -> tuple[ScribeRoundsImport, ...]: ...
