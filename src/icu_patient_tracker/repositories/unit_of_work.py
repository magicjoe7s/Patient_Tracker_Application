"""Database-agnostic transaction boundary for related repository operations."""

from __future__ import annotations

from types import TracebackType
from typing import Literal, Protocol, Self

from icu_patient_tracker.repositories.general_task_repository import GeneralTaskRepository
from icu_patient_tracker.repositories.patient_repository import PatientRepository
from icu_patient_tracker.repositories.scribe_rounds_repository import ScribeRoundsRepository


class UnitOfWork(Protocol):
    """Coordinate repositories participating in one atomic transaction."""

    patients: PatientRepository
    scribe_rounds: ScribeRoundsRepository
    general_tasks: GeneralTaskRepository

    def __enter__(self) -> Self:
        """Open a transaction and initialize participating repositories."""
        ...

    def __exit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> Literal[False]:
        """Commit success, roll back failure, and always close resources."""
        ...

    def commit(self) -> None:
        """Commit all staged repository operations atomically."""
        ...

    def rollback(self) -> None:
        """Discard all staged repository operations."""
        ...
