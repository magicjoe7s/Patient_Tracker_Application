"""Persistence contract for patient-independent housekeeping items."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from icu_patient_tracker.domain.task import Task


class GeneralTaskRepository(Protocol):
    def list(self) -> tuple[Task, ...]: ...

    def get(self, task_id: UUID) -> Task | None: ...

    def save(self, task: Task) -> None: ...

    def delete(self, task_id: UUID) -> bool: ...
