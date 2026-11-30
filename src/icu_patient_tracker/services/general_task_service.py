"""Use cases for the General housekeeping pile, which belongs to no patient."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from icu_patient_tracker.domain.enums import (
    AdmissionStatus,
    ClinicalPriority,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.exceptions import DomainError
from icu_patient_tracker.domain.general_task import GENERAL_ID, GENERAL_LABEL
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.persistence.exceptions import PersistenceError
from icu_patient_tracker.repositories.unit_of_work import UnitOfWork
from icu_patient_tracker.services.common import ServiceBase
from icu_patient_tracker.services.events import TaskChanged
from icu_patient_tracker.services.exceptions import InvalidOperationError, TaskNotFoundError
from icu_patient_tracker.services.task_service import TaskBoardRow

_TERMINAL = {TaskStatus.COMPLETED, TaskStatus.CANCELLED}


def board_rows(tasks: tuple[Task, ...]) -> tuple[TaskBoardRow, ...]:
    """Present General housekeeping on the task board without a patient or day."""
    return tuple(
        TaskBoardRow(
            GENERAL_ID, GENERAL_LABEL, AdmissionStatus.ADMITTED, GENERAL_ID, 0, "", task
        )
        for task in tasks
    )


class GeneralTaskService(ServiceBase):
    """Add, edit, check off, and delete housekeeping that is not tied to a patient."""

    def list(self, *, include_completed: bool = True) -> tuple[Task, ...]:
        try:
            with self._unit_of_work_factory() as unit_of_work:
                tasks = unit_of_work.general_tasks.list()
        except PersistenceError as error:
            raise self._translate(error) from error
        return tasks if include_completed else tuple(t for t in tasks if t.status not in _TERMINAL)

    def add(
        self,
        title: str,
        *,
        description: str = "",
        priority: ClinicalPriority = ClinicalPriority.ROUTINE,
    ) -> Task:
        try:
            task = Task(
                GENERAL_ID,
                GENERAL_ID,
                title,
                description=description,
                priority=priority,
                category=TaskCategory.HOUSEKEEPING,
                carry_forward=False,
            )
            task.lineage_id = task.id
        except DomainError as error:
            raise InvalidOperationError(str(error)) from error
        self._write(lambda unit_of_work: unit_of_work.general_tasks.save(task))
        self._publisher.publish(TaskChanged(str(task.id), "created"))
        return task

    def update(
        self,
        task_id: UUID,
        *,
        title: str | None = None,
        priority: ClinicalPriority | None = None,
    ) -> Task:
        return self._mutate(
            task_id, "updated", lambda task: task.update_details(title=title, priority=priority)
        )

    def complete(self, task_id: UUID, at: datetime | None = None) -> Task:
        return self._mutate(task_id, "completed", lambda task: task.complete(at))

    def reopen(self, task_id: UUID) -> Task:
        return self._mutate(task_id, "reopened", lambda task: task.reopen())

    def delete(self, task_id: UUID) -> None:
        def remove(unit_of_work: UnitOfWork) -> None:
            if not unit_of_work.general_tasks.delete(task_id):
                raise TaskNotFoundError(f"Task {task_id} was not found.")

        self._write(remove)
        self._publisher.publish(TaskChanged(str(task_id), "deleted"))

    def adopt_patient_housekeeping(self) -> int:
        """Move housekeeping still filed under patients into the General pile.

        Runs at startup. It also catches items that arrive later from a computer
        that has not been updated yet. Each item keeps its title, priority, and
        done state, and notes which patient it came from.
        """
        moved = 0

        def adopt(unit_of_work: UnitOfWork) -> None:
            nonlocal moved
            for patient in unit_of_work.patients.list():
                changed = False
                for day in patient.hospital_days:
                    for task in tuple(day.tasks):
                        if task.category is not TaskCategory.HOUSEKEEPING:
                            continue
                        day.remove_task(task.id)
                        changed = True
                        note = f"From {patient.name}"
                        general = Task(
                            GENERAL_ID,
                            GENERAL_ID,
                            task.title,
                            description=(
                                f"{note}: {task.description}" if task.description else note
                            ),
                            status=task.status,
                            priority=task.priority,
                            completed_at=task.completed_at,
                            category=TaskCategory.HOUSEKEEPING,
                            carry_forward=False,
                            lineage_id=task.id,
                            id=task.id,
                            created_at=task.created_at,
                            updated_at=task.updated_at,
                        )
                        unit_of_work.general_tasks.save(general)
                        moved += 1
                if changed:
                    unit_of_work.patients.save(patient)

        self._write(adopt)
        if moved:
            self._publisher.publish(TaskChanged(str(GENERAL_ID), "adopted"))
        return moved

    def _mutate(self, task_id: UUID, operation: str, change: Callable[[Task], None]) -> Task:
        updated: Task | None = None

        def apply(unit_of_work: UnitOfWork) -> None:
            nonlocal updated
            task = unit_of_work.general_tasks.get(task_id)
            if task is None:
                raise TaskNotFoundError(f"Task {task_id} was not found.")
            change(task)
            unit_of_work.general_tasks.save(task)
            updated = task

        self._write(apply)
        assert updated is not None
        self._publisher.publish(TaskChanged(str(task_id), operation))
        return updated

    def _write(self, action: Callable[[UnitOfWork], None]) -> None:
        try:
            with self._unit_of_work_factory() as unit_of_work:
                action(unit_of_work)
        except DomainError as error:
            raise InvalidOperationError(str(error)) from error
        except PersistenceError as error:
            raise self._translate(error) from error
