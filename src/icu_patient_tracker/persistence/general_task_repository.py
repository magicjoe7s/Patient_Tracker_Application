"""SQLAlchemy persistence for the General housekeeping pile."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from icu_patient_tracker.domain.enums import TaskCategory
from icu_patient_tracker.domain.general_task import GENERAL_ID
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.persistence.exceptions import TransactionError
from icu_patient_tracker.persistence.orm_models import GeneralTaskRecord


class SqlAlchemyGeneralTaskRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def list(self) -> tuple[Task, ...]:
        try:
            records = self._session.scalars(
                select(GeneralTaskRecord).order_by(
                    GeneralTaskRecord.created_at, GeneralTaskRecord.id
                )
            )
            return tuple(self._to_task(record) for record in records)
        except SQLAlchemyError as error:
            raise TransactionError("General housekeeping could not be loaded.") from error

    def get(self, task_id: UUID) -> Task | None:
        try:
            record = self._session.get(GeneralTaskRecord, task_id)
        except SQLAlchemyError as error:
            raise TransactionError("General housekeeping could not be loaded.") from error
        return self._to_task(record) if record is not None else None

    def save(self, task: Task) -> None:
        try:
            record = self._session.get(GeneralTaskRecord, task.id)
            if record is None:
                record = GeneralTaskRecord(id=task.id, created_at=task.created_at)
                self._session.add(record)
            record.title = task.title
            record.description = task.description
            record.status = task.status
            record.priority = task.priority
            record.completed_at = task.completed_at
            record.updated_at = task.updated_at
        except SQLAlchemyError as error:
            raise TransactionError("General housekeeping could not be saved.") from error

    def delete(self, task_id: UUID) -> bool:
        try:
            record = self._session.get(GeneralTaskRecord, task_id)
            if record is None:
                return False
            self._session.delete(record)
            return True
        except SQLAlchemyError as error:
            raise TransactionError("General housekeeping could not be deleted.") from error

    @staticmethod
    def _to_task(record: GeneralTaskRecord) -> Task:
        return Task(
            GENERAL_ID,
            GENERAL_ID,
            record.title,
            description=record.description,
            status=record.status,
            priority=record.priority,
            completed_at=record.completed_at,
            category=TaskCategory.HOUSEKEEPING,
            carry_forward=False,
            lineage_id=record.id,
            id=record.id,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )
