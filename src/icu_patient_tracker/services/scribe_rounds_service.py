"""Review-first import of immutable scribe rounds into guided rounds and tasks."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from icu_patient_tracker.domain.enums import (
    AdmissionStatus,
    RoundShiftType,
    TaskBucket,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.rounds import RoundNote
from icu_patient_tracker.domain.scribe_rounds import (
    ScribeRoundsEntry,
    ScribeRoundsImport,
)
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.persistence.exceptions import PersistenceError
from icu_patient_tracker.services.common import ServiceBase, UnitOfWorkFactory
from icu_patient_tracker.services.events import EventPublisher, PatientChanged, TaskChanged
from icu_patient_tracker.services.exceptions import InvalidOperationError
from icu_patient_tracker.services.scribe_rounds_parser import (
    ScribeRoundsDocument,
    parse_scribe_rounds,
)


class ScribeRoundsService(ServiceBase):
    """Store the exact source and apply only explicitly matched patient rows."""

    def __init__(
        self,
        unit_of_work_factory: UnitOfWorkFactory,
        publisher: EventPublisher | None = None,
    ) -> None:
        super().__init__(unit_of_work_factory, publisher)

    @staticmethod
    def parse(value: str) -> ScribeRoundsDocument:
        return parse_scribe_rounds(value)

    def import_document(
        self,
        document: ScribeRoundsDocument,
        matches: dict[int, UUID | None],
        *,
        selected_plans: dict[int, tuple[str, ...]] | None = None,
        rounds_date: date,
        shift_type: RoundShiftType,
        shift_id: UUID,
    ) -> ScribeRoundsImport:
        imported_at = datetime.now(UTC)
        created_task_ids: list[UUID] = []
        changed_patients: list[UUID] = []
        try:
            with self._unit_of_work_factory() as unit_of_work:
                if unit_of_work.scribe_rounds.hash_exists(document.source_hash):
                    raise InvalidOperationError("These exact scribe rounds were already imported.")
                patients = {patient.id: patient for patient in unit_of_work.patients.list()}
                imported = ScribeRoundsImport(
                    source_hash=document.source_hash,
                    source_title=document.title,
                    source_text=document.source_text,
                    rounds_date=rounds_date,
                    shift_type=shift_type,
                    shift_id=shift_id,
                    imported_at=imported_at,
                )
                entries: list[ScribeRoundsEntry] = []
                for block in document.patients:
                    plan_items = (
                        selected_plans.get(block.source_order, block.plan)
                        if selected_plans is not None
                        else block.plan
                    )
                    patient_id = matches.get(block.source_order)
                    patient = patients.get(patient_id) if patient_id is not None else None
                    day = None
                    task_ids: list[UUID] = []
                    applied_at = None
                    if patient is not None and patient.admission_status is AdmissionStatus.ADMITTED:
                        day = next(
                            (
                                item
                                for item in patient.hospital_days
                                if item.calendar_date == rounds_date
                            ),
                            None,
                        )
                        if day is None:
                            day = max(patient.hospital_days, key=lambda item: item.day_number)
                        reviews = [
                            item for item in patient.round_reviews if item.shift_id == shift_id
                        ]
                        if not reviews:
                            raise InvalidOperationError(
                                f"{patient.name} is not part of the selected rounds shift."
                            )
                        review = max(reviews, key=lambda item: item.segment)
                        review.notes.append(RoundNote(block.canonical_markdown, imported_at))
                        open_titles = {
                            task.title.strip().casefold(): task
                            for task in day.tasks
                            if task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
                        }
                        for plan_item in plan_items:
                            existing = open_titles.get(plan_item.casefold())
                            if existing is not None:
                                task_ids.append(existing.id)
                                continue
                            task = Task(
                                patient.id,
                                day.id,
                                plan_item,
                                category=TaskCategory.CLINICAL,
                                bucket=(
                                    TaskBucket.OVERNIGHT
                                    if shift_type is RoundShiftType.OVERNIGHT
                                    else TaskBucket.TODAY
                                ),
                                source=f"scribe-rounds:{imported.id}",
                            )
                            day.add_task(task)
                            open_titles[plan_item.casefold()] = task
                            task_ids.append(task.id)
                            created_task_ids.append(task.id)
                        unit_of_work.patients.save(patient)
                        changed_patients.append(patient.id)
                        applied_at = imported_at
                    entries.append(
                        ScribeRoundsEntry(
                            import_id=imported.id,
                            source_order=block.source_order,
                            service=block.service,
                            source_patient_name=block.patient_name,
                            matched_patient_id=patient.id if patient is not None else None,
                            hospital_day_id=day.id if day is not None else None,
                            markdown_text=block.canonical_markdown,
                            plan_items=block.plan,
                            task_ids=tuple(task_ids),
                            applied_at=applied_at,
                        )
                    )
                imported = ScribeRoundsImport(
                    id=imported.id,
                    source_hash=imported.source_hash,
                    source_title=imported.source_title,
                    source_text=imported.source_text,
                    rounds_date=imported.rounds_date,
                    shift_type=imported.shift_type,
                    shift_id=imported.shift_id,
                    imported_at=imported.imported_at,
                    entries=tuple(entries),
                )
                unit_of_work.scribe_rounds.add(imported)
        except PersistenceError as error:
            raise self._translate(error) from error
        for patient_id in dict.fromkeys(changed_patients):
            self._publisher.publish(PatientChanged(str(patient_id), "scribe_rounds_imported"))
        for task_id in created_task_ids:
            self._publisher.publish(TaskChanged(str(task_id), "created_from_scribe_rounds"))
        return imported

    def list_for_patient(self, patient_id: UUID) -> tuple[ScribeRoundsImport, ...]:
        try:
            with self._unit_of_work_factory() as unit_of_work:
                return unit_of_work.scribe_rounds.list_for_patient(patient_id)
        except PersistenceError as error:
            raise self._translate(error) from error
