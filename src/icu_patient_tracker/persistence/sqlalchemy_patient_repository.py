"""SQLAlchemy-backed patient aggregate repository."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, ScalarSelect, Select, case, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from icu_patient_tracker.domain.enums import (
    Acuity,
    AdmissionStatus,
    CareMode,
    SOAPDocumentType,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.persistence.aggregate_cache import WROTE_KEY, AggregateCache
from icu_patient_tracker.persistence.clinical_capture import capture
from icu_patient_tracker.persistence.exceptions import (
    ConstraintViolationError,
    DuplicateIdentityError,
    RecordNotFoundError,
    TransactionError,
)
from icu_patient_tracker.persistence.mapping import patient_from_record, patient_to_record
from icu_patient_tracker.persistence.orm_models import (
    HospitalDayRecord,
    InstrumentationRecord,
    PatientRecord,
    ProblemListRecord,
    ProblemRecord,
    ReminderRecord,
    RoundNoteRecord,
    RoundPatientReviewRecord,
    SOAPDocumentRecord,
    TaskRecord,
)


@dataclass(frozen=True, slots=True)
class PatientOverview:
    """Lightweight patient-list row that never hydrates the clinical graph."""

    id: UUID
    mrn: str | None
    name: str
    species: str
    admission_status: AdmissionStatus
    acuity: Acuity
    one_line_summary: str
    active_order: int
    soap_uploaded: bool
    pending_problem_reviews: int = 0
    care_mode: CareMode = CareMode.ICU
    open_todos: int = 0
    pending_diagnostics: int = 0
    overdue_tasks: int = 0
    arrived_at: datetime | None = None


OPEN_TASK_EXCLUDED_STATUSES = (TaskStatus.COMPLETED, TaskStatus.CANCELLED)


class SqlAlchemyPatientRepository:
    """Persist complete patient aggregates without exposing SQLAlchemy to callers."""

    def __init__(self, session: Session, cache: AggregateCache | None = None) -> None:
        self._session = session
        self._cache = cache
        self._logger = logging.getLogger(__name__)

    def add(self, patient: Patient) -> None:
        """Stage a new patient aggregate and detect identity conflicts immediately."""
        if self.exists(patient.id):
            raise DuplicateIdentityError(f"Patient {patient.id!s} already exists.")
        if patient.mrn is not None and self.mrn_exists(patient.mrn):
            raise DuplicateIdentityError(f"Patient MRN {patient.mrn!r} already exists.")
        try:
            self._session.add(patient_to_record(patient))
            self._session.flush()
            capture(self._session, patient.id, patient)
        except IntegrityError as error:
            self._session.rollback()
            raise ConstraintViolationError(
                "The patient aggregate violates a persistence constraint."
            ) from error
        except (SQLAlchemyError, ValueError) as error:
            self._session.rollback()
            raise TransactionError("The patient aggregate could not be added.") from error

    def get(self, patient_id: UUID) -> Patient:
        """Load a complete aggregate or report its absence explicitly."""
        # A session that already flushed writes must read its own uncommitted state.
        cache = None if self._session.info.get(WROTE_KEY) else self._cache
        if cache is not None:
            cached = cache.get(patient_id)
            if cached is not None:
                return cached
            generation = cache.generation
        try:
            record = self._session.scalars(self._aggregate_query(patient_id)).one_or_none()
        except SQLAlchemyError as error:
            raise TransactionError("The patient aggregate could not be loaded.") from error
        if record is None:
            raise RecordNotFoundError(f"Patient {patient_id!s} was not found.")
        try:
            patient = patient_from_record(record)
        except (ValueError, TypeError) as error:
            raise ConstraintViolationError(
                f"Stored patient {patient_id!s} contains invalid domain data."
            ) from error
        if cache is not None:
            cache.put(patient, generation)
        return patient

    def get_by_mrn(self, mrn: str) -> Patient:
        """Load a complete aggregate by its optional unique MRN."""
        try:
            record = self._session.scalars(
                self._aggregate_query().where(PatientRecord.mrn == mrn)
            ).one_or_none()
        except SQLAlchemyError as error:
            raise TransactionError("The patient aggregate could not be loaded.") from error
        if record is None:
            raise RecordNotFoundError(f"Patient MRN {mrn!r} was not found.")
        return patient_from_record(record)

    def list(
        self,
        *,
        status: AdmissionStatus | None = None,
        reminder_due_before: datetime | None = None,
    ) -> tuple[Patient, ...]:
        """Load all aggregates in deterministic display order."""
        statement = self._aggregate_query().order_by(PatientRecord.name, PatientRecord.id)
        if status is not None:
            statement = statement.where(PatientRecord.admission_status == status)
        if reminder_due_before is not None:
            statement = statement.where(
                PatientRecord.id.in_(
                    select(HospitalDayRecord.patient_id)
                    .join(TaskRecord, TaskRecord.hospital_day_id == HospitalDayRecord.id)
                    .join(ReminderRecord, ReminderRecord.task_id == TaskRecord.id)
                    .where(
                        func.julianday(ReminderRecord.trigger_at)
                        <= func.julianday(reminder_due_before.isoformat()),
                        ReminderRecord.status.in_(("pending", "snoozed")),
                    )
                ),
                PatientRecord.admission_status.not_in(("archived", "deceased")),
            )
        try:
            records = self._session.scalars(statement).unique().all()
            return tuple(patient_from_record(record) for record in records)
        except SQLAlchemyError as error:
            raise TransactionError("Patient aggregates could not be listed.") from error
        except (ValueError, TypeError) as error:
            raise ConstraintViolationError(
                "A stored patient aggregate contains invalid domain data."
            ) from error

    def list_overviews(
        self, *, status: AdmissionStatus | None = None, now: datetime | None = None
    ) -> tuple[PatientOverview, ...]:
        """List patient header data without loading days, tasks, SOAP, or rounds."""
        reference = (now or datetime.now(UTC)).isoformat()
        latest_acuity = (
            select(HospitalDayRecord.acuity)
            .where(HospitalDayRecord.patient_id == PatientRecord.id)
            .order_by(HospitalDayRecord.day_number.desc())
            .limit(1)
            .scalar_subquery()
        )
        latest_day_id = (
            select(HospitalDayRecord.id)
            .where(HospitalDayRecord.patient_id == PatientRecord.id)
            .order_by(HospitalDayRecord.calendar_date.desc())
            .limit(1)
            .correlate(PatientRecord)
            .scalar_subquery()
        )
        latest_day_uploaded = (
            select(HospitalDayRecord.emr_uploaded)
            .where(HospitalDayRecord.id == latest_day_id)
            .correlate(PatientRecord)
            .scalar_subquery()
        )

        def latest_document_uploaded(kind: SOAPDocumentType) -> ScalarSelect[int]:
            return (
                select(func.count(SOAPDocumentRecord.id))
                .where(
                    SOAPDocumentRecord.hospital_day_id == latest_day_id,
                    SOAPDocumentRecord.document_type == kind,
                    SOAPDocumentRecord.emr_uploaded.is_(True),
                )
                .correlate(PatientRecord)
                .scalar_subquery()
            )

        # ER and Hospitalist upload state belongs to the note, not the legacy day flag.
        latest_soap_uploaded = case(
            (
                PatientRecord.care_mode == CareMode.ER.value,
                latest_document_uploaded(SOAPDocumentType.ADMISSION),
            ),
            (
                PatientRecord.care_mode == CareMode.HOSPITALIST.value,
                latest_document_uploaded(SOAPDocumentType.PROGRESS),
            ),
            else_=latest_day_uploaded,
        )
        pending_reviews = (
            select(func.count(ProblemRecord.id))
            .join(ProblemListRecord, ProblemRecord.problem_list_id == ProblemListRecord.id)
            .join(HospitalDayRecord, ProblemListRecord.hospital_day_id == HospitalDayRecord.id)
            .where(
                HospitalDayRecord.id == latest_day_id,
                HospitalDayRecord.problem_review_enabled.is_(True),
                PatientRecord.care_mode == "icu",
                ProblemRecord.source_problem_id.is_not(None),
                ProblemRecord.relevance_reviewed_at.is_(None),
                ProblemRecord.status.not_in(("resolved", "inactive")),
            )
            .correlate(PatientRecord)
            .scalar_subquery()
        )
        latest_arrival = (
            select(HospitalDayRecord.start_at)
            .where(HospitalDayRecord.patient_id == PatientRecord.id)
            .order_by(HospitalDayRecord.calendar_date.desc())
            .limit(1)
            .correlate(PatientRecord)
            .scalar_subquery()
        )

        def latest_day_task_count(*conditions: ColumnElement[bool]) -> ScalarSelect[int]:
            return (
                select(func.count(TaskRecord.id))
                .where(
                    TaskRecord.hospital_day_id == latest_day_id,
                    TaskRecord.status.not_in(OPEN_TASK_EXCLUDED_STATUSES),
                    *conditions,
                )
                .correlate(PatientRecord)
                .scalar_subquery()
            )

        open_todos = latest_day_task_count(TaskRecord.category == TaskCategory.CLINICAL)
        pending_diagnostics = latest_day_task_count(TaskRecord.category == TaskCategory.DIAGNOSTIC)
        overdue_tasks = latest_day_task_count(
            TaskRecord.due_at.is_not(None),
            func.julianday(TaskRecord.due_at) < func.julianday(reference),
        )
        statement = select(
            PatientRecord.id,
            PatientRecord.mrn,
            PatientRecord.name,
            PatientRecord.species,
            PatientRecord.admission_status,
            latest_acuity,
            PatientRecord.acuity,
            PatientRecord.one_line_summary,
            PatientRecord.active_order,
            latest_soap_uploaded,
            pending_reviews,
            PatientRecord.care_mode,
            open_todos,
            pending_diagnostics,
            overdue_tasks,
            latest_arrival,
        )
        if status is not None:
            statement = statement.where(PatientRecord.admission_status == status)
        try:
            rows = self._session.execute(statement).all()
            return tuple(
                PatientOverview(
                    id=row[0],
                    mrn=row[1],
                    name=row[2],
                    species=row[3],
                    admission_status=row[4],
                    acuity=row[5] or row[6],
                    one_line_summary=row[7],
                    active_order=row[8],
                    soap_uploaded=bool(row[9]),
                    pending_problem_reviews=int(row[10] or 0),
                    care_mode=CareMode(row[11]),
                    open_todos=int(row[12] or 0),
                    pending_diagnostics=int(row[13] or 0),
                    overdue_tasks=int(row[14] or 0),
                    arrived_at=row[15],
                )
                for row in rows
            )
        except SQLAlchemyError as error:
            raise TransactionError("Patient overviews could not be listed.") from error

    def save(self, patient: Patient) -> None:
        """Replace an aggregate inside the surrounding transaction."""
        existing = self._session.get(PatientRecord, patient.id)
        if existing is None:
            raise RecordNotFoundError(f"Patient {patient.id!s} was not found.")
        if patient.mrn is not None and self.mrn_exists(patient.mrn, excluding=patient.id):
            raise DuplicateIdentityError(f"Patient MRN {patient.mrn!r} already exists.")
        try:
            replacement = patient_to_record(patient)
            self._session.delete(existing)
            self._session.flush()
            self._session.add(replacement)
            self._session.flush()
            capture(self._session, patient.id, patient)
        except IntegrityError as error:
            self._session.rollback()
            raise ConstraintViolationError(
                "The updated patient aggregate violates a persistence constraint."
            ) from error
        except (SQLAlchemyError, ValueError) as error:
            self._session.rollback()
            raise TransactionError("The patient aggregate could not be saved.") from error

    def delete(self, patient_id: UUID) -> None:
        """Delete a complete patient aggregate after an explicit caller request."""
        record = self._session.get(PatientRecord, patient_id)
        if record is None:
            raise RecordNotFoundError(f"Patient {patient_id!s} was not found.")
        try:
            self._session.delete(record)
            self._session.flush()
            capture(self._session, patient_id, None)
        except IntegrityError as error:
            self._session.rollback()
            raise ConstraintViolationError(
                "The patient aggregate cannot be deleted while referenced."
            ) from error
        except SQLAlchemyError as error:
            self._session.rollback()
            raise TransactionError("The patient aggregate could not be deleted.") from error

    def exists(self, patient_id: UUID) -> bool:
        """Check identity existence without loading the aggregate graph."""
        try:
            return self._session.get(PatientRecord, patient_id) is not None
        except SQLAlchemyError as error:
            raise TransactionError("Patient identity could not be checked.") from error

    def mrn_exists(self, mrn: str, *, excluding: UUID | None = None) -> bool:
        """Check optional MRN uniqueness without loading the aggregate graph."""
        statement = select(PatientRecord.id).where(PatientRecord.mrn == mrn)
        if excluding is not None:
            statement = statement.where(PatientRecord.id != excluding)
        try:
            return self._session.scalar(statement) is not None
        except SQLAlchemyError as error:
            raise TransactionError("Patient MRN uniqueness could not be checked.") from error

    @staticmethod
    def _aggregate_query(patient_id: UUID | None = None) -> Select[Any]:
        statement = select(PatientRecord).options(
            selectinload(PatientRecord.hospital_days)
            .selectinload(HospitalDayRecord.problem_list)
            .selectinload(ProblemListRecord.problems),
            selectinload(PatientRecord.hospital_days)
            .selectinload(HospitalDayRecord.instrumentation)
            .selectinload(InstrumentationRecord.devices),
            selectinload(PatientRecord.hospital_days)
            .selectinload(HospitalDayRecord.tasks)
            .selectinload(TaskRecord.reminder),
            selectinload(PatientRecord.hospital_days)
            .selectinload(HospitalDayRecord.soap_documents)
            .selectinload(SOAPDocumentRecord.problem_links),
            selectinload(PatientRecord.round_reviews).selectinload(RoundPatientReviewRecord.passes),
            selectinload(PatientRecord.round_reviews)
            .selectinload(RoundPatientReviewRecord.notes)
            .selectinload(RoundNoteRecord.promotions),
        )
        return (
            statement.where(PatientRecord.id == patient_id) if patient_id is not None else statement
        )
