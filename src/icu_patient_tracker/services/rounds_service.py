"""Guided day and overnight rounds over canonical patient aggregates."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from icu_patient_tracker.domain.diagnostic_result import DiagnosticResult
from icu_patient_tracker.domain.enums import (
    AdmissionStatus,
    ClinicalPriority,
    DocumentStatus,
    ProblemStatus,
    ReminderScheduleType,
    RoundNoteStatus,
    RoundPromotionType,
    RoundShiftType,
    SOAPDocumentType,
    SOAPUpdateType,
    TaskBucket,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.exceptions import DomainError
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.reminder import Reminder
from icu_patient_tracker.domain.rounds import RoundNote, RoundPass, RoundPatientReview
from icu_patient_tracker.domain.soap_document import SOAPDocument
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.persistence.exceptions import PersistenceError
from icu_patient_tracker.services.common import ServiceBase
from icu_patient_tracker.services.events import PatientChanged, SOAPChanged
from icu_patient_tracker.services.exceptions import InvalidOperationError

CHECKLIST_KEYS = ("one_liner", "problems", "tasks", "diagnostics", "devices")


@dataclass(frozen=True, slots=True)
class RoundsRow:
    patient_id: UUID
    patient_name: str
    review_id: UUID
    hospital_day_id: UUID | None
    position: int
    state: str
    next_check_at: datetime | None
    acuity: str
    urgent_open: bool


class RoundsService(ServiceBase):
    """Persist shift progress and promotions without creating parallel clinical data."""

    def start(self, shift_type: RoundShiftType, *, started_at: datetime | None = None) -> UUID:
        started = started_at or datetime.now(UTC)
        shift_id = uuid4()
        try:
            with self._unit_of_work_factory() as unit_of_work:
                patients = unit_of_work.patients.list()
                admitted = sorted(
                    (
                        item
                        for item in patients
                        if item.admission_status is AdmissionStatus.ADMITTED
                    ),
                    key=lambda item: (item.active_order, item.name.casefold()),
                )
                for position, patient in enumerate(admitted):
                    patient.add_round_review(
                        RoundPatientReview(
                            patient.id,
                            shift_id,
                            shift_type,
                            started,
                            position,
                            hospital_day_id=self._latest_open_day_id(patient),
                        )
                    )
                    unit_of_work.patients.save(patient)
        except (DomainError, ValueError) as error:
            raise InvalidOperationError(str(error)) from error
        except PersistenceError as error:
            raise self._translate(error) from error
        return shift_id

    def active(self) -> tuple[UUID, RoundShiftType] | None:
        with self._unit_of_work_factory() as unit_of_work:
            reviews = [
                review
                for patient in unit_of_work.patients.list()
                for review in patient.round_reviews
                if review.ended_at is None
            ]
        if not reviews:
            return None
        latest = max(reviews, key=lambda item: item.started_at)
        return latest.shift_id, latest.shift_type

    def recent_ended(self) -> tuple[UUID, RoundShiftType] | None:
        with self._unit_of_work_factory() as unit_of_work:
            reviews = [
                review
                for patient in unit_of_work.patients.list()
                for review in patient.round_reviews
                if review.ended_at is not None
            ]
        if not reviews:
            return None
        latest = max(reviews, key=lambda item: item.ended_at or item.started_at)
        return latest.shift_id, latest.shift_type

    def ensure_roster(self, shift_id: UUID) -> None:
        try:
            with self._unit_of_work_factory() as unit_of_work:
                patients = unit_of_work.patients.list()
                existing = [
                    review
                    for patient in patients
                    for review in patient.round_reviews
                    if review.shift_id == shift_id
                ]
                if not existing:
                    raise InvalidOperationError("The rounds shift was not found.")
                template = min(existing, key=lambda item: item.started_at)
                members = {item.patient_id for item in existing}
                position = max((item.position for item in existing), default=-1) + 1
                for patient in patients:
                    if (
                        patient.admission_status is AdmissionStatus.ADMITTED
                        and patient.id not in members
                    ):
                        patient.add_round_review(
                            RoundPatientReview(
                                patient.id,
                                shift_id,
                                template.shift_type,
                                template.started_at,
                                position,
                                hospital_day_id=self._latest_open_day_id(patient),
                            )
                        )
                        unit_of_work.patients.save(patient)
                        position += 1
        except PersistenceError as error:
            raise self._translate(error) from error

    def rows(self, shift_id: UUID, *, now: datetime | None = None) -> tuple[RoundsRow, ...]:
        current = now or datetime.now(UTC)
        with self._unit_of_work_factory() as unit_of_work:
            patients = unit_of_work.patients.list()
        rows = []
        for patient in patients:
            reviews = [item for item in patient.round_reviews if item.shift_id == shift_id]
            if not reviews:
                continue
            review = max(reviews, key=lambda item: item.segment)
            latest = review.latest_pass
            if patient.admission_status is not AdmissionStatus.ADMITTED:
                state = "Left census"
            elif review.hospital_day_id is None:
                state = "Needs hospital day"
            elif latest is None:
                state = "Not reviewed"
            elif latest.next_check_at is not None and latest.next_check_at <= current:
                state = "Recheck due"
            elif latest.next_check_at is not None:
                state = "Watching"
            else:
                state = "Reviewed"
            rows.append(
                RoundsRow(
                    patient.id,
                    patient.name,
                    review.id,
                    review.hospital_day_id,
                    review.position,
                    state,
                    latest.next_check_at if latest else None,
                    patient.acuity.value,
                    any(
                        task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
                        and task.priority in {ClinicalPriority.URGENT, ClinicalPriority.CRITICAL}
                        for day in patient.hospital_days
                        if day.id == review.hospital_day_id
                        for task in day.tasks
                    ),
                )
            )
        return tuple(sorted(rows, key=lambda item: item.position))

    def reorder(self, shift_id: UUID, patient_ids: tuple[UUID, ...]) -> None:
        positions = {patient_id: index for index, patient_id in enumerate(patient_ids)}
        with self._unit_of_work_factory() as unit_of_work:
            for patient in unit_of_work.patients.list():
                changed = False
                for review in patient.round_reviews:
                    if review.shift_id == shift_id and patient.id in positions:
                        review.position = positions[patient.id]
                        changed = True
                if changed:
                    unit_of_work.patients.save(patient)

    def review(self, patient_id: UUID, review_id: UUID) -> tuple[Patient, RoundPatientReview]:
        with self._unit_of_work_factory() as unit_of_work:
            patient = self._patient(unit_of_work, patient_id)
            return patient, self._review(patient, review_id)

    def add_note(self, patient_id: UUID, review_id: UUID, text: str) -> RoundNote:
        note = RoundNote(text, datetime.now(UTC))
        self._mutate(patient_id, review_id, lambda review, _patient: review.notes.append(note))
        return note

    def edit_note(self, patient_id: UUID, review_id: UUID, note_id: UUID, text: str) -> None:
        def change(review: RoundPatientReview, _patient: Patient) -> None:
            note = self._note(review, note_id)
            if note.promotions:
                raise InvalidOperationError("A promoted note cannot be edited; add a correction.")
            note.text = text.strip()
            if not note.text:
                raise InvalidOperationError("Rounds note text is required.")

        self._mutate(patient_id, review_id, change)

    def dismiss_note(self, patient_id: UUID, review_id: UUID, note_id: UUID) -> None:
        def change(review: RoundPatientReview, _patient: Patient) -> None:
            self._note(review, note_id).status = RoundNoteStatus.DISMISSED

        self._mutate(patient_id, review_id, change)

    def promote(
        self,
        patient_id: UUID,
        review_id: UUID,
        note_id: UUID,
        destination: RoundPromotionType,
        target_id: UUID | None = None,
    ) -> UUID | None:
        created_id: UUID | None = None

        def change(review: RoundPatientReview, patient: Patient) -> None:
            nonlocal created_id
            if review.hospital_day_id is None:
                raise InvalidOperationError("Create or select a hospital day first.")
            day = self._day(patient, review.hospital_day_id)
            note = self._note(review, note_id)
            if destination in {RoundPromotionType.TASK, RoundPromotionType.DIAGNOSTIC}:
                task = Task(
                    patient.id,
                    day.id,
                    note.text,
                    category=(
                        TaskCategory.DIAGNOSTIC
                        if destination is RoundPromotionType.DIAGNOSTIC
                        else TaskCategory.CLINICAL
                    ),
                    bucket=(
                        TaskBucket.DIAGNOSTIC
                        if destination is RoundPromotionType.DIAGNOSTIC
                        else TaskBucket.OVERNIGHT
                    ),
                    source=f"rounds:{review.shift_id}",
                )
                day.add_task(task)
                created_id = task.id
            elif destination is RoundPromotionType.DIAGNOSTIC_RESULT:
                if target_id is None:
                    raise InvalidOperationError("Choose a pending diagnostic.")
                task = day.get_task(target_id)
                if task.category is not TaskCategory.DIAGNOSTIC:
                    raise InvalidOperationError("The selected task is not a diagnostic.")
                if task.diagnostic_result is None:
                    task.attach_diagnostic_result(
                        DiagnosticResult(patient.id, day.id, task.id, note.text)
                    )
                else:
                    task.diagnostic_result.update(note.text)
                if task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}:
                    task.complete()
                created_id = task.id
            elif destination is RoundPromotionType.PROBLEM_DETAIL:
                if target_id is None:
                    raise InvalidOperationError("Choose an active problem.")
                problem = day.problem_list.get(target_id)
                detail = f"{problem.description}\n{note.text}".strip()
                problem.update_details(description=detail)
                created_id = problem.id
            note.promote(destination, created_id or target_id)

        self._mutate(patient_id, review_id, change)
        return created_id

    def mark_reviewed(
        self,
        patient_id: UUID,
        review_id: UUID,
        confirmations: tuple[str, ...],
        *,
        review_update: str = "",
        warnings_acknowledged: bool = False,
        next_check_at: datetime | None = None,
    ) -> RoundPass:
        result: RoundPass | None = None

        def change(review: RoundPatientReview, patient: Patient) -> None:
            nonlocal result
            if review.hospital_day_id is None:
                raise InvalidOperationError("Create or select a hospital day first.")
            day = self._day(patient, review.hospital_day_id)
            prior = review.latest_pass
            if prior is not None and prior.recheck_task_id is not None:
                try:
                    task = day.get_task(prior.recheck_task_id)
                    if task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}:
                        task.complete()
                except DomainError:
                    pass
            recheck_id = None
            if next_check_at is not None:
                task = Task(
                    patient.id,
                    day.id,
                    "Overnight rounds recheck",
                    priority=ClinicalPriority.ROUTINE,
                    due_at=next_check_at,
                    bucket=TaskBucket.OVERNIGHT,
                    source=f"rounds:{review.shift_id}",
                    carry_forward=False,
                )
                task.attach_reminder(
                    Reminder(
                        task.id,
                        patient.id,
                        day.id,
                        next_check_at,
                        f"Rounds recheck: {patient.name}",
                        ReminderScheduleType.ABSOLUTE,
                    )
                )
                day.add_task(task)
                recheck_id = task.id
            result = RoundPass(
                datetime.now(UTC),
                confirmations,
                review_update,
                warnings_acknowledged,
                next_check_at,
                recheck_id,
            )
            review.passes.append(result)

        self._mutate(patient_id, review_id, change)
        assert result is not None
        return result

    def rebind(self, patient_id: UUID, review_id: UUID, day_id: UUID) -> RoundPatientReview:
        created: RoundPatientReview | None = None

        def change(review: RoundPatientReview, patient: Patient) -> None:
            nonlocal created
            self._day(patient, day_id)
            if review.hospital_day_id == day_id:
                created = review
                return
            review.ended_at = datetime.now(UTC)
            created = RoundPatientReview(
                patient.id,
                review.shift_id,
                review.shift_type,
                review.started_at,
                review.position,
                hospital_day_id=day_id,
                segment=review.segment + 1,
            )
            patient.add_round_review(created)

        self._mutate(patient_id, review_id, change)
        assert created is not None
        return created

    def completion_warnings(self, shift_id: UUID) -> tuple[str, ...]:
        rows = self.rows(shift_id)
        with self._unit_of_work_factory() as unit_of_work:
            patients = unit_of_work.patients.list()
        unreviewed = sum(row.state in {"Not reviewed", "Needs hospital day"} for row in rows)
        urgent = sum(row.urgent_open for row in rows)
        unclassified = sum(
            1
            for patient in patients
            for review in patient.round_reviews
            if review.shift_id == shift_id
            for note in review.notes
            if note.status is RoundNoteStatus.ACTIVE and not note.promotions
        )
        warnings = []
        if unreviewed:
            warnings.append(f"{unreviewed} patient(s) remain unreviewed")
        if urgent:
            warnings.append(f"{urgent} patient(s) have urgent or critical work open")
        if unclassified:
            warnings.append(f"{unclassified} active note(s) are not promoted or dismissed")
        return tuple(warnings)

    def end(self, shift_id: UUID) -> None:
        """Publish each patient independently; rerunning resumes unfinished publication."""
        with self._unit_of_work_factory() as unit_of_work:
            ids = tuple(
                patient.id
                for patient in unit_of_work.patients.list()
                if any(review.shift_id == shift_id for review in patient.round_reviews)
            )
        for patient_id in ids:
            self._publish_patient(patient_id, shift_id)

    def reopen(self, shift_id: UUID) -> None:
        with self._unit_of_work_factory() as unit_of_work:
            for patient in unit_of_work.patients.list():
                changed = False
                for review in patient.round_reviews:
                    if review.shift_id == shift_id:
                        review.ended_at = None
                        changed = True
                if changed:
                    unit_of_work.patients.save(patient)

    def warnings(self, patient: Patient, review: RoundPatientReview) -> tuple[str, ...]:
        if review.hospital_day_id is None:
            return ("No open hospital day",)
        day = next(item for item in patient.hospital_days if item.id == review.hospital_day_id)
        values = []
        if not patient.one_line_summary:
            values.append("One-liner is empty")
        if not any(
            problem.status is not ProblemStatus.RESOLVED for problem in day.problem_list.problems
        ):
            values.append("No active problems")
        if any(
            task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
            and task.priority in {ClinicalPriority.URGENT, ClinicalPriority.CRITICAL}
            for task in day.tasks
        ):
            values.append("Urgent or critical work remains open")
        return tuple(values)

    def _publish_patient(self, patient_id: UUID, shift_id: UUID) -> None:
        now = datetime.now(UTC)
        soap_ids = []
        with self._unit_of_work_factory() as unit_of_work:
            patient = self._patient(unit_of_work, patient_id)
            reviews = [item for item in patient.round_reviews if item.shift_id == shift_id]
            for review in reviews:
                if review.hospital_day_id is None:
                    review.ended_at = now
                    continue
                lines = []
                if review.shift_type is RoundShiftType.OVERNIGHT:
                    for item in review.passes:
                        if item.review_update and item.published_at is None:
                            lines.append(
                                f"- {item.reviewed_at.astimezone():%H:%M} — {item.review_update}"
                            )
                            item.published_at = now
                    for note in review.notes:
                        for promotion in note.promotions:
                            if (
                                promotion.destination is RoundPromotionType.SOAP
                                and promotion.published_at is None
                            ):
                                lines.append(
                                    f"- {note.occurred_at.astimezone():%H:%M} — {note.text}"
                                )
                                promotion.published_at = now
                if lines:
                    day = self._day(patient, review.hospital_day_id)
                    editable = [item for item in day.soap_documents if item.is_editable]
                    if editable:
                        document = max(editable, key=lambda item: item.updated_at)
                        document.update_markdown(
                            _append_overnight_course(document.markdown_text, lines)
                        )
                    else:
                        document = SOAPDocument(
                            patient.id,
                            day.id,
                            SOAPDocumentType.DAILY,
                            "Rounds",
                            update_type=SOAPUpdateType.ORIGINAL,
                            status=DocumentStatus.DRAFT,
                            markdown_text=_append_overnight_course("", lines),
                        )
                        day.add_soap_document(document)
                    soap_ids.append(document.id)
                review.ended_at = now
            unit_of_work.patients.save(patient)
        self._publisher.publish(PatientChanged(str(patient_id), "rounds_updated"))
        for soap_id in soap_ids:
            self._publisher.publish(SOAPChanged(str(soap_id), "overnight_course_published"))

    def _mutate(
        self,
        patient_id: UUID,
        review_id: UUID,
        change: Callable[[RoundPatientReview, Patient], None],
    ) -> None:
        try:
            with self._unit_of_work_factory() as unit_of_work:
                patient = self._patient(unit_of_work, patient_id)
                review = self._review(patient, review_id)
                change(review, patient)
                unit_of_work.patients.save(patient)
        except (DomainError, ValueError) as error:
            raise InvalidOperationError(str(error)) from error
        except PersistenceError as error:
            raise self._translate(error) from error
        self._publisher.publish(PatientChanged(str(patient_id), "rounds_updated"))

    @staticmethod
    def _review(patient: Patient, review_id: UUID) -> RoundPatientReview:
        try:
            return next(item for item in patient.round_reviews if item.id == review_id)
        except StopIteration as error:
            raise InvalidOperationError("The rounds patient was not found.") from error

    @staticmethod
    def _note(review: RoundPatientReview, note_id: UUID) -> RoundNote:
        try:
            return next(item for item in review.notes if item.id == note_id)
        except StopIteration as error:
            raise InvalidOperationError("The rounds note was not found.") from error

    @staticmethod
    def _latest_open_day_id(patient: Patient) -> UUID | None:
        open_days = [day for day in patient.hospital_days if day.end_at is None]
        return max(open_days, key=lambda day: day.start_at).id if open_days else None


def _append_overnight_course(markdown: str, lines: list[str]) -> str:
    heading = "## Overnight Course"
    content = markdown.rstrip()
    if heading not in content:
        return f"{content}\n\n{heading}\n".lstrip() + "\n".join(lines)
    return f"{content}\n" + "\n".join(lines)
