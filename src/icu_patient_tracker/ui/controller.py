"""Presentation coordinator translating user intent into service calls."""

from __future__ import annotations

import logging
import threading
import time as timing
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, time
from functools import partial
from pathlib import Path
from uuid import UUID

from PySide6.QtCore import QObject, Signal

from icu_patient_tracker.app.config import AppConfig
from icu_patient_tracker.domain.device import Device
from icu_patient_tracker.domain.enums import (
    Acuity,
    AdmissionStatus,
    CareMode,
    ClinicalPriority,
    CodeStatus,
    DeviceType,
    ProblemStatus,
    RoundPromotionType,
    RoundShiftType,
    SOAPDocumentType,
    TaskBucket,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.general_task import is_general
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.problem import Problem
from icu_patient_tracker.domain.rounds import RoundNote, RoundPass, RoundPatientReview
from icu_patient_tracker.domain.scribe_rounds import ScribeRoundsImport
from icu_patient_tracker.domain.soap_document import SOAPDocument
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.services.analytics_service import AnalyticsService, AnalyticsSnapshot
from icu_patient_tracker.services.autosave_coordinator import AutosaveCoordinator
from icu_patient_tracker.services.backup_service import BackupDescriptor, BackupService
from icu_patient_tracker.services.clipboard_service import ClipboardService
from icu_patient_tracker.services.diagnostic_result_service import DiagnosticResultService
from icu_patient_tracker.services.exceptions import ApplicationServiceError, PatientNotFoundError
from icu_patient_tracker.services.general_task_service import GeneralTaskService, board_rows
from icu_patient_tracker.services.hospital_day_service import HospitalDayService
from icu_patient_tracker.services.instrumentation_service import InstrumentationService
from icu_patient_tracker.services.patient_service import NewPatientEntry, PatientService
from icu_patient_tracker.services.problem_service import ProblemService
from icu_patient_tracker.services.recovery_service import RecoveryService, RecoverySnapshot
from icu_patient_tracker.services.reminder_service import ReminderService
from icu_patient_tracker.services.rounds_service import RoundsRow, RoundsService
from icu_patient_tracker.services.sandbox_service import (
    SandboxExtractionPreview,
    SandboxService,
)
from icu_patient_tracker.services.scribe_rounds_parser import ScribeRoundsDocument
from icu_patient_tracker.services.scribe_rounds_service import ScribeRoundsService
from icu_patient_tracker.services.search_service import (
    SearchFilters,
    SearchResult,
    SearchService,
    SearchSort,
    SearchView,
)
from icu_patient_tracker.services.settings_service import SettingsService
from icu_patient_tracker.services.soap_service import SOAPService
from icu_patient_tracker.services.soap_sync import SOAPSyncReceipt
from icu_patient_tracker.services.task_service import TaskBoardRow, TaskService
from icu_patient_tracker.ui.context import PresentationContext
from icu_patient_tracker.utils.diagnostic_text import parse_diagnostic_text
from icu_patient_tracker.utils.problem_list_text import ProblemListEntry
from icu_patient_tracker.utils.task_input import TaskInput, parse_task_input


@dataclass(frozen=True, slots=True)
class ServiceBundle:
    """Explicit presentation dependencies assembled only by the composition root."""

    patients: PatientService
    days: HospitalDayService
    problems: ProblemService
    tasks: TaskService
    diagnostic_results: DiagnosticResultService
    instrumentation: InstrumentationService
    soap: SOAPService
    sandbox: SandboxService
    search: SearchService
    settings: SettingsService
    reminders: ReminderService
    backup: BackupService
    clipboard: ClipboardService
    analytics: AnalyticsService
    recovery: RecoveryService
    rounds: RoundsService
    scribe_rounds: ScribeRoundsService
    general_tasks: GeneralTaskService


@dataclass(frozen=True, slots=True)
class PendingEditorSave:
    revision: int
    operation: Callable[[], None]
    recovery_values: dict[str, str] | None = None


@dataclass(frozen=True, slots=True)
class OperationTiming:
    action: str
    elapsed_seconds: float
    occurred_at: datetime


def _then[T](action: Callable[[], object], value: T) -> Callable[[], T]:
    """Run a command that returns nothing, then report ``value`` to ``_call``."""

    def run() -> T:
        action()
        return value

    return run


class PresentationController(QObject):
    """Own selected context, pending editor commits, and service error translation."""

    context_changed = Signal(object)
    save_status_changed = Signal(str)
    error_raised = Signal(str, str)
    operation_status = Signal(str)
    performance_sample = Signal(object)
    problem_review_checkpoint = Signal(object, int)
    soap_sync_applied = Signal(object)
    soap_sync_cleared = Signal()

    def __init__(self, services: ServiceBundle) -> None:
        super().__init__()
        self.services = services
        self.context = PresentationContext()
        self._autosave: AutosaveCoordinator | None = None
        self._pending_savers: dict[str, PendingEditorSave] = {}
        self._pending_revision = 0
        self._pending_lock = threading.RLock()
        self._operation_timings: deque[OperationTiming] = deque(maxlen=50)
        self._timing_lock = threading.Lock()
        self._announced_sync: object | None = None
        self._logger = logging.getLogger(__name__)

    def attach_autosave(self, autosave: AutosaveCoordinator) -> None:
        """Complete the composition cycle after the save callback is constructed."""
        if self._autosave is not None:
            raise RuntimeError("Autosave is already attached.")
        self._autosave = autosave

    def start_rounds(self, shift_type: RoundShiftType) -> UUID | None:
        if not self.flush_pending():
            return None
        return self._call("Start rounds", lambda: self.services.rounds.start(shift_type))

    def active_rounds(self) -> tuple[UUID, RoundShiftType] | None:
        return self._call("Load active rounds", self.services.rounds.active)

    def recent_rounds(self) -> tuple[UUID, RoundShiftType] | None:
        return self._call("Load recent rounds", self.services.rounds.recent_ended)

    def rounds_rows(self, shift_id: UUID) -> tuple[RoundsRow, ...]:
        self._call("Update rounds roster", lambda: self.services.rounds.ensure_roster(shift_id))
        return self._call("Load rounds census", lambda: self.services.rounds.rows(shift_id)) or ()

    def rounds_review(
        self, patient_id: UUID, review_id: UUID
    ) -> tuple[Patient, RoundPatientReview] | None:
        return self._call(
            "Load rounds patient", lambda: self.services.rounds.review(patient_id, review_id)
        )

    def add_round_note(self, patient_id: UUID, review_id: UUID, text: str) -> RoundNote | None:
        return self._call(
            "Save rounds note",
            lambda: self.services.rounds.add_note(patient_id, review_id, text),
        )

    def edit_round_note(self, patient_id: UUID, review_id: UUID, note_id: UUID, text: str) -> bool:
        return bool(
            self._call(
                "Edit rounds note",
                _then(
                    lambda: self.services.rounds.edit_note(patient_id, review_id, note_id, text),
                    True,
                ),
            )
        )

    def promote_round_note(
        self,
        patient_id: UUID,
        review_id: UUID,
        note_id: UUID,
        destination: RoundPromotionType,
        target_id: UUID | None = None,
    ) -> UUID | None:
        return self._call(
            "Promote rounds note",
            lambda: self.services.rounds.promote(
                patient_id, review_id, note_id, destination, target_id
            ),
        )

    def dismiss_round_note(self, patient_id: UUID, review_id: UUID, note_id: UUID) -> bool:
        return bool(
            self._call(
                "Dismiss rounds note",
                _then(
                    lambda: self.services.rounds.dismiss_note(patient_id, review_id, note_id), True
                ),
            )
        )

    def mark_rounds_reviewed(
        self,
        patient_id: UUID,
        review_id: UUID,
        confirmations: tuple[str, ...],
        *,
        review_update: str,
        warnings_acknowledged: bool,
        next_check_at: datetime | None,
    ) -> RoundPass | None:
        return self._call(
            "Complete rounds review",
            lambda: self.services.rounds.mark_reviewed(
                patient_id,
                review_id,
                confirmations,
                review_update=review_update,
                warnings_acknowledged=warnings_acknowledged,
                next_check_at=next_check_at,
            ),
        )

    def reorder_rounds(self, shift_id: UUID, patient_ids: tuple[UUID, ...]) -> bool:
        return bool(
            self._call(
                "Reorder rounds",
                _then(lambda: self.services.rounds.reorder(shift_id, patient_ids), True),
            )
        )

    def rebind_rounds_day(
        self, patient_id: UUID, review_id: UUID, day_id: UUID
    ) -> RoundPatientReview | None:
        return self._call(
            "Bind rounds hospital day",
            lambda: self.services.rounds.rebind(patient_id, review_id, day_id),
        )

    def reopen_rounds(self, shift_id: UUID) -> bool:
        return bool(
            self._call("Reopen rounds", _then(lambda: self.services.rounds.reopen(shift_id), True))
        )

    def end_rounds(self, shift_id: UUID) -> bool:
        if not self.flush_pending():
            return False
        return bool(
            self._call("End rounds", _then(lambda: self.services.rounds.end(shift_id), True))
        )

    def scribe_rounds_patients(self) -> tuple[Patient, ...]:
        """Return admitted patients available for explicit import matching."""
        return (
            self._call(
                "Load scribe rounds patient choices",
                lambda: self.services.patients.list(status=AdmissionStatus.ADMITTED),
            )
            or ()
        )

    def import_scribe_rounds(
        self,
        document: ScribeRoundsDocument,
        matches: dict[int, UUID | None],
        *,
        selected_plans: dict[int, tuple[str, ...]] | None = None,
        rounds_date: date,
        shift_type: RoundShiftType,
    ) -> ScribeRoundsImport | None:
        """Create or reuse a guided shift, then atomically apply the reviewed import."""
        if not self.flush_pending():
            return None
        active = self.active_rounds()
        shift_id: UUID | None
        if active is not None and active[1] is shift_type:
            shift_id = active[0]
        else:
            shift_id = self.start_rounds(shift_type)
        if shift_id is None:
            return None
        roster_shift_id = shift_id
        if (
            self._call(
                "Update rounds roster",
                _then(lambda: self.services.rounds.ensure_roster(roster_shift_id), True),
            )
            is None
        ):
            return None
        return self._call(
            "Import scribe rounds",
            lambda: self.services.scribe_rounds.import_document(
                document,
                matches,
                selected_plans=selected_plans,
                rounds_date=rounds_date,
                shift_type=shift_type,
                shift_id=shift_id,
            ),
        )

    def selected_scribe_rounds(self) -> tuple[ScribeRoundsImport, ...]:
        patient_id = self.context.patient_id
        if patient_id is None:
            return ()
        return (
            self._call(
                "Load scribe rounds",
                lambda: self.services.scribe_rounds.list_for_patient(patient_id),
            )
            or ()
        )

    def patients(
        self,
        query: str = "",
        *,
        status: AdmissionStatus | None = AdmissionStatus.ADMITTED,
        sort: SearchSort = SearchSort.MANUAL,
        view: SearchView = SearchView.ALL_ACTIVE,
    ) -> tuple[SearchResult, ...]:
        # Census reads run on every refresh; report failures but never raise into Qt.
        return (
            self._call(
                "Load census",
                lambda: self.services.search.search(
                    query, filters=SearchFilters(status=status, view=view), sort=sort
                ),
            )
            or ()
        )

    def create_patient(
        self,
        *,
        name: str,
        species: str,
        mrn: str | None = None,
        care_mode: CareMode = CareMode.ICU,
    ) -> Patient | None:
        if not self.flush_pending():
            return None

        def create_or_open() -> Patient:
            recorded_mrn = mrn.strip() if mrn is not None else ""
            if recorded_mrn:
                try:
                    return self.services.patients.get_by_mrn(recorded_mrn)
                except PatientNotFoundError:
                    pass
            return self.services.patients.create(
                mrn=mrn, name=name, species=species, care_mode=care_mode
            )

        return self._call("Create or open patient", create_or_open)

    def create_patients(self, entries: tuple[NewPatientEntry, ...]) -> tuple[Patient, ...] | None:
        if not self.flush_pending():
            return None
        return self._call("Bulk add patients", lambda: self.services.patients.create_many(entries))

    def change_patient_care_mode(self, care_mode: CareMode) -> Patient | None:
        """Flush the outgoing workspace before switching its patient-level mode."""
        patient_id = self._require_patient()
        if patient_id is None or not self.flush_pending():
            return None
        patient = self._call(
            "Change care mode",
            lambda: self.services.patients.change_care_mode(patient_id, care_mode),
        )
        if patient is not None:
            self.context_changed.emit(self.context)
        return patient

    def rename_patient(self, patient_id: UUID, name: str) -> Patient | None:
        return self._call(
            "Rename patient",
            lambda: self.services.patients.update_summary(patient_id, name=name),
        )

    def update_patient_identity_details(
        self, patient_id: UUID, *, mrn: str | None, species: str
    ) -> Patient | None:
        return self._call(
            "Update patient details",
            lambda: self.services.patients.update_identity_details(
                patient_id, mrn=mrn, species=species
            ),
        )

    def update_patient_profile(
        self,
        patient_id: UUID,
        *,
        name: str,
        species: str,
        mrn: str | None,
        one_line_summary: str,
        code_status: CodeStatus,
        blood_type: str | None,
        acuity: Acuity,
    ) -> Patient | None:
        """Save the complete patient-owned summary without changing its UUID."""
        current = self._call("Load patient summary", lambda: self.services.patients.get(patient_id))
        if current is None:
            return None
        profile_changed = any(
            (
                current.name != name,
                current.species != species,
                current.mrn != mrn,
                current.one_line_summary != one_line_summary,
                current.code_status is not code_status,
                current.blood_type != blood_type,
                current.acuity is not acuity,
            )
        )
        patient = current
        if profile_changed:
            updated = self._call(
                "Save patient summary",
                lambda: self.services.patients.update_profile(
                    patient_id,
                    name=name,
                    species=species,
                    mrn=mrn,
                    one_line_summary=one_line_summary,
                    code_status=code_status,
                    blood_type=blood_type,
                    acuity=acuity,
                ),
            )
            if updated is None:
                return None
            patient = updated
        day_id = self.context.hospital_day_id
        if self.context.patient_id == patient_id and day_id is not None:
            day = self._call(
                "Load selected-day acuity", lambda: self.services.days.get(patient_id, day_id)
            )
            if day is None:
                return None
            acuity_changed = day.acuity is not acuity
            if acuity_changed:
                day = self._call(
                    "Synchronize selected-day acuity",
                    lambda: self.services.days.update(patient_id, day_id, acuity=acuity),
                )
                if day is None:
                    return None
            sections: list[str] = []
            if current.code_status is not code_status or acuity_changed:
                sections.append("meta")
            if current.one_line_summary != one_line_summary:
                sections.append("one_liner")
            if sections:
                self._refresh_existing_soap_sections(patient_id, day_id, tuple(sections))
        return patient

    def change_patient_status(self, patient_id: UUID, status: AdmissionStatus) -> Patient | None:
        return self._call(
            "Change patient status",
            lambda: self.services.patients.change_status(patient_id, status),
        )

    def readmit_patient(self, patient_id: UUID) -> Patient | None:
        return self._call("Readmit patient", lambda: self.services.patients.reactivate(patient_id))

    def archive_patient(self, patient_id: UUID) -> Patient | None:
        return self._call("Archive patient", lambda: self.services.patients.archive(patient_id))

    def purge_patient(self, patient_id: UUID) -> bool:
        def purge() -> bool:
            self.services.patients.purge(patient_id)
            return True

        removed = self._call("Permanently delete patient", purge)
        if removed:
            self.context.select_patient(None)
            self.context_changed.emit(self.context)
        return bool(removed)

    def move_active_patient(self, patient_id: UUID, offset: int) -> tuple[Patient, ...] | None:
        def move() -> tuple[Patient, ...]:
            active = list(self.services.patients.list(status=AdmissionStatus.ADMITTED))
            current = next(
                (index for index, patient in enumerate(active) if patient.id == patient_id), -1
            )
            destination = current + offset
            if current < 0 or destination < 0 or destination >= len(active):
                return tuple(active)
            active[current], active[destination] = active[destination], active[current]
            return self.services.patients.reorder_active(tuple(patient.id for patient in active))

        return self._call("Reorder active census", move)

    def select_patient(self, patient_id: UUID | None) -> bool:
        if not self.flush_pending():
            return False
        self.context.select_patient(patient_id)
        if patient_id is not None:
            days = self.services.days.list(patient_id)
            self.context.select_day(days[-1].id if days else None)
        self.context_changed.emit(self.context)
        return True

    def select_day(self, day_id: UUID | None) -> bool:
        if not self.flush_pending():
            return False
        self.context.select_day(day_id)
        self.context_changed.emit(self.context)
        return True

    def selected_patient(self) -> Patient | None:
        if self.context.patient_id is None:
            return None
        return self._call(
            "Load patient",
            lambda: self.services.patients.get(self.context.patient_id or UUID(int=0)),
        )

    def selected_day(self) -> HospitalDay | None:
        if self.context.patient_id is None or self.context.hospital_day_id is None:
            return None
        return self._call(
            "Load hospital day",
            lambda: self.services.days.get(
                self.context.patient_id or UUID(int=0),
                self.context.hospital_day_id or UUID(int=0),
            ),
        )

    def problem_review_count(self) -> int:
        from icu_patient_tracker.domain.problem_review import pending_review_count

        patient, day = self.selected_patient(), self.selected_day()
        return 0 if patient is None or day is None else pending_review_count(patient, day)

    def set_problem_reviewed(self, problem_id: UUID, reviewed: bool) -> Problem | None:
        if not self.flush_pending():
            return None
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Review problem",
                lambda: self.services.problems.set_relevance_reviewed(
                    *context, problem_id, reviewed
                ),
            )
        )

    def undo_problem_review(
        self, before: tuple[Problem, ...], after: tuple[Problem, ...]
    ) -> tuple[Problem, ...] | None:
        if not self.flush_pending():
            return None
        context = self._require_day()
        return (
            None if context is None else self._call(
                "Undo problem review",
                lambda: self.services.problems.undo_review(*context, before, after),
            )
        )

    def _emit_problem_review_checkpoint(
        self, before: HospitalDay | None, after: HospitalDay | None
    ) -> None:
        if (
            before is not None
            and after is not None
            and not before.emr_uploaded
            and after.emr_uploaded
        ):
            count = self.problem_review_count()
            if count:
                self.problem_review_checkpoint.emit(after.id, count)

    def problems(self) -> tuple[Problem, ...]:
        context = self._require_day()
        return () if context is None else self.services.problems.list(*context)

    def tasks(self) -> tuple[Task, ...]:
        context = self._require_day()
        return () if context is None else self.services.tasks.list_for_day(*context)

    def diagnostic_tasks_for(self, patient_id: UUID, day_id: UUID) -> tuple[Task, ...]:
        """Load diagnostic tasks for an explicit, stable capture context."""
        tasks = self._call(
            "Load diagnostics",
            lambda: self.services.tasks.list_for_day(patient_id, day_id),
        )
        return (
            ()
            if tasks is None
            else tuple(
                task
                for task in tasks
                if task.category is TaskCategory.DIAGNOSTIC
                and task.status is not TaskStatus.CANCELLED
            )
        )

    def diagnostic_text(self, patient_id: UUID, day_id: UUID) -> str:
        """Render the selected day's canonical diagnostics as editable checklist text."""
        return "\n".join(
            self.diagnostic_result_line(task)
            for task in self.diagnostic_tasks_for(patient_id, day_id)
        )

    def replace_diagnostic_text(self, patient_id: UUID, day_id: UUID, value: str) -> bool:
        """Reconcile free-form checklist lines with canonical diagnostic tasks."""
        parsed = parse_diagnostic_text(value)
        if len({entry.title.casefold() for entry in parsed}) != len(parsed):
            self.error_raised.emit(
                "Duplicate diagnostic", "Each diagnostic title can appear only once."
            )
            return False
        return (
            self._call(
                "Save diagnostics",
                lambda: self.services.tasks.replace_diagnostics_from(patient_id, day_id, parsed),
            )
            is not None
        )

    @staticmethod
    def diagnostic_result_line(task: Task, *, include_checkbox: bool = True) -> str:
        """Render the agreed compact same-line diagnostic projection."""
        marker = "x" if task.status is TaskStatus.COMPLETED else " "
        title = task.title.strip().rstrip(":")
        result = (
            " ".join(task.diagnostic_result.result_text.split())
            if task.diagnostic_result is not None
            else ""
        )
        prefix = f"- [{marker}] " if include_checkbox else ""
        return f"{prefix}{title}{f': {result}' if result else ''}"

    def record_diagnostic_result(
        self,
        patient_id: UUID,
        day_id: UUID,
        task_id: UUID,
        result_text: str,
        *,
        complete: bool,
    ) -> Task | None:
        """Persist a result, then refresh only diagnostics in an existing SOAP."""
        task = self._call(
            "Save diagnostic result",
            lambda: self.services.diagnostic_results.record(
                patient_id,
                day_id,
                task_id,
                result_text,
                complete=complete,
            ),
        )
        if task is None:
            return None
        day = self._call(
            "Load hospital day",
            lambda: self.services.days.get(patient_id, day_id),
        )
        if day is not None and day.soap_documents:
            config = self.settings()
            resident = config.soap_daytime_resident if config is not None else ""
            latest = max(day.soap_documents, key=lambda document: document.updated_at)
            self._call(
                "Refresh SOAP diagnostics",
                lambda: self.services.soap.refresh_markdown(
                    patient_id,
                    day_id,
                    latest.id,
                    sections=("diagnostics",),
                    daytime_resident=resident,
                ),
            )
        return task

    def task_board(
        self,
        category: TaskCategory | None = None,
        *,
        include_completed: bool = False,
    ) -> tuple[TaskBoardRow, ...]:
        rows = self.services.tasks.board(
            category=category,
            include_completed=include_completed,
        )
        if category in {None, TaskCategory.HOUSEKEEPING}:
            rows = (
                *rows,
                *board_rows(
                    self.services.general_tasks.list(include_completed=include_completed)
                ),
            )
        return rows

    def select_task_board_row(self, row: TaskBoardRow) -> bool:
        """Atomically navigate to the canonical patient/day owning a board row."""
        if is_general(row.patient_id):
            return False
        if not self.flush_pending():
            return False
        self.context.select_patient(row.patient_id)
        self.context.select_day(row.hospital_day_id)
        self.context_changed.emit(self.context)
        return True

    def devices(self) -> tuple[Device, ...]:
        context = self._require_day()
        return () if context is None else self.services.instrumentation.list(*context)

    def settings(self) -> AppConfig | None:
        return self._call("Load settings", self.services.settings.get)

    def update_settings(self, **changes: object) -> AppConfig | None:
        return self._call("Update settings", lambda: self.services.settings.update(**changes))

    def analytics_snapshot(self) -> AnalyticsSnapshot | None:
        return self._call("Load analytics", self.services.analytics.snapshot)

    def create_backup(self) -> Path | None:
        if not self.flush_pending():
            return None
        return self._call("Create backup", lambda: self.services.backup.create(label="manual"))

    def inspect_backup(self, path: Path) -> BackupDescriptor | None:
        return self._call("Verify backup", lambda: self.services.backup.inspect(path))

    def restore_backup(self, descriptor: BackupDescriptor) -> Path | None:
        if not self.flush_pending():
            return None
        safety_backup = self._call(
            "Restore backup",
            lambda: self.services.backup.restore(
                descriptor.path,
                expected_sha256=descriptor.sha256,
            ),
        )
        if safety_backup is not None:
            self._pending_savers.clear()
            self.context.select_patient(None)
            self.context.is_dirty = False
            self.context.save_status = "Restored — pre-restore safety backup created"
            self.save_status_changed.emit(self.context.save_status)
            self.context_changed.emit(self.context)
        return safety_backup

    def copy_analytics(self, snapshot: AnalyticsSnapshot) -> bool:
        copied = self._call("Copy analytics", lambda: self.services.analytics.copy_report(snapshot))
        if copied is None:
            return False
        self.operation_status.emit("Analytics report copied to clipboard")
        return True

    def reset_settings(self) -> AppConfig | None:
        return self._call("Reset settings", self.services.settings.reset)

    def copy_chart(self) -> bool:
        context = self._require_day()
        if context is None or not self.flush_pending():
            return False
        copied = self._call("Copy Chart", lambda: self.services.clipboard.copy_chart(*context))
        if copied is None:
            return False
        self.operation_status.emit("Chart copied to clipboard")
        return True

    def update_patient_mrn(self, patient_id: UUID, mrn: str | None) -> Patient | None:
        return self._call("Update MRN", lambda: self.services.patients.update_mrn(patient_id, mrn))

    def copy_mrn(self) -> bool:
        patient_id = self._require_patient()
        if patient_id is None or not self.flush_pending():
            return False
        copied = self._call("Copy MRN", lambda: self.services.clipboard.copy_mrn(patient_id))
        if copied is None:
            return False
        self.operation_status.emit("MRN copied to clipboard")
        return True

    def copy_patient_name(self) -> bool:
        patient_id = self._require_patient()
        if patient_id is None or not self.flush_pending():
            return False
        copied = self._call(
            "Copy patient name",
            lambda: self.services.clipboard.copy_patient_name(patient_id),
        )
        if copied is None:
            return False
        self.operation_status.emit("Patient name copied to clipboard")
        return True

    def copy_soap(self, document_id: UUID | None = None, *, label: str = "SOAP") -> bool:
        context = self._require_day()
        if context is None or not self.flush_pending():
            return False
        before = self.selected_day()
        copied = self._call(
            f"Copy {label}",
            lambda: self.services.clipboard.copy_soap(*context, document_id),
        )
        if copied is None:
            return False
        self._emit_problem_review_checkpoint(before, self.selected_day())
        self.operation_status.emit(f"{label} copied to clipboard and marked uploaded")
        return True

    def set_document_emr_uploaded(self, document_id: UUID, uploaded: bool) -> HospitalDay | None:
        if not self.flush_pending():
            return None
        context = self._require_day()
        before = self.selected_day()
        after = (
            None
            if context is None
            else self._call(
                "Update document EMR upload status",
                lambda: self.services.clipboard.set_document_emr_uploaded(
                    *context, document_id, uploaded
                ),
            )
        )
        self._emit_problem_review_checkpoint(before, after)
        return after

    def set_emr_uploaded(self, uploaded: bool) -> HospitalDay | None:
        if not self.flush_pending():
            return None
        context = self._require_day()
        before = self.selected_day()
        after = (
            None
            if context is None
            else self._call(
                "Update EMR upload status",
                lambda: self.services.clipboard.set_emr_uploaded(*context, uploaded),
            )
        )
        self._emit_problem_review_checkpoint(before, after)
        return after

    def minimize_after_copy(self) -> bool:
        config = self.settings()
        return config.minimize_after_copy if config is not None else False

    def create_day(self, start_at: datetime, label: str | None = None) -> HospitalDay | None:
        patient_id = self._require_patient()
        if patient_id is None or not self.flush_pending():
            return None
        patient = self.selected_patient()
        day = self._call(
            "Create hospital day",
            lambda: self.services.days.create(
                patient_id,
                start_at=start_at,
                label=label,
                carry_problems=patient is None or patient.care_mode is not CareMode.ER,
            ),
        )
        if day is not None:
            self.context.select_day(day.id)
            self.context_changed.emit(self.context)
        return day

    def update_day(
        self,
        *,
        acuity: Acuity,
        label: str | None,
        treatment_changes: str,
        physical_examination: str,
        assessment: str,
        clinical_summary: str,
    ) -> HospitalDay | None:
        context = self._require_day()
        if context is None:
            return None
        patient_id, day_id = context
        current = self._call(
            "Load hospital day before save",
            lambda: self.services.days.get(patient_id, day_id),
        )
        if current is None:
            return None
        changed_sections: list[str] = []
        if current.acuity is not acuity:
            changed_sections.append("meta")
        if current.physical_examination != physical_examination:
            changed_sections.append("physical_examination")
        if current.treatment_changes != treatment_changes:
            changed_sections.append("treatment_changes")
        if current.assessment != assessment:
            changed_sections.append("assessment")
        if current.clinical_summary != clinical_summary:
            changed_sections.append("diagnostics")
        day_changed = bool(changed_sections) or current.label != label
        if not day_changed:
            return current
        day = self._call(
            "Save hospital day",
            lambda: self.services.days.update(
                patient_id,
                day_id,
                acuity=acuity,
                label=label,
                treatment_changes=treatment_changes,
                physical_examination=physical_examination,
                assessment=assessment,
                clinical_summary=clinical_summary,
            ),
        )
        if day is not None and current.acuity is not acuity:
            patient = self._call(
                "Load patient acuity", lambda: self.services.patients.get(patient_id)
            )
            if patient is not None and patient.acuity is not acuity:
                self._call(
                    "Synchronize patient acuity",
                    lambda: self.services.patients.update_summary(patient_id, acuity=acuity),
                )
        if day is not None and changed_sections:
            self._refresh_existing_soap_sections(patient_id, day_id, tuple(changed_sections))
        return day

    def _refresh_existing_soap_sections(
        self, patient_id: UUID, day_id: UUID, sections: tuple[str, ...]
    ) -> None:
        day = self._call(
            "Load SOAP header context",
            lambda: self.services.days.get(patient_id, day_id),
        )
        if day is None or not day.soap_documents:
            return
        daily_documents = tuple(
            document
            for document in day.soap_documents
            if document.document_type is SOAPDocumentType.DAILY
        )
        if not daily_documents:
            return
        latest = max(daily_documents, key=lambda document: document.updated_at)
        config = self.settings()
        daytime_resident = config.soap_daytime_resident if config is not None else ""
        self._call(
            "Refresh SOAP synchronized fields",
            lambda: self.services.soap.refresh_markdown(
                patient_id,
                day_id,
                latest.id,
                sections=sections,
                daytime_resident=daytime_resident,
            ),
        )

    def refresh_selected_problem_list_in_soap(self) -> None:
        """Project canonical problem changes into the selected day's existing SOAP."""
        context = self._require_day()
        if context is not None:
            self._refresh_existing_soap_sections(*context, ("problem_list",))

    def refresh_selected_er_sections(self, sections: tuple[str, ...]) -> None:
        """Refresh clean, existing ER documents without creating unopened tabs."""
        context = self._require_day()
        if context is None:
            return
        patient_id, day_id = context
        day = self._call(
            "Load ER document context",
            lambda: self.services.days.get(patient_id, day_id),
        )
        if day is None:
            return
        editor_keys = {
            SOAPDocumentType.ADMISSION: "er-apso",
            SOAPDocumentType.PROGRESS: "er-progress",
        }
        for document in day.soap_documents:
            editor_key = editor_keys.get(document.document_type)
            if editor_key is None or self.has_pending_editor(editor_key):
                continue
            self._call(
                "Refresh ER synchronized fields",
                partial(
                    self.services.soap.refresh_markdown,
                    patient_id,
                    day_id,
                    document.id,
                    sections=sections,
                ),
            )

    def add_problem(
        self,
        title: str,
        *,
        description: str = "",
        priority: ClinicalPriority = ClinicalPriority.ROUTINE,
        assessment: str = "",
        plan: str = "",
        notes: str = "",
    ) -> Problem | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Add problem",
                lambda: self.services.problems.add(
                    *context,
                    title=title,
                    description=description,
                    priority=priority,
                    assessment=assessment,
                    plan=plan,
                    notes=notes,
                ),
            )
        )

    def update_problem(
        self,
        problem_id: UUID,
        *,
        confirm_review: bool = False,
        title: str,
        description: str | None = None,
        priority: ClinicalPriority,
        assessment: str | None = None,
        plan: str | None = None,
        notes: str | None = None,
    ) -> tuple[Problem, ...] | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Edit problem",
                lambda: self.services.problems.update_from(
                    *context,
                    problem_id,
                    confirm_review=confirm_review,
                    title=title,
                    description=description,
                    priority=priority,
                    assessment=assessment,
                    plan=plan,
                    notes=notes,
                ),
            )
        )

    def set_problem_status(
        self, problem_id: UUID, status: ProblemStatus
    ) -> tuple[Problem, ...] | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Change problem status",
                lambda: self.services.problems.change_status_from(*context, problem_id, status),
            )
        )

    def remove_problem(self, problem_id: UUID) -> tuple[Problem, ...] | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Remove problem",
                lambda: self.services.problems.remove_from(*context, problem_id),
            )
        )

    def replace_problem_titles(self, titles: tuple[str, ...]) -> tuple[Problem, ...] | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Update running problem list",
                lambda: self.services.problems.replace_titles_from(*context, titles),
            )
        )

    def replace_problem_entries(
        self, entries: tuple[ProblemListEntry, ...]
    ) -> tuple[Problem, ...] | None:
        """Update the canonical ordered list with nested supporting details."""
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Update running problem list",
                lambda: self.services.problems.replace_entries_from(*context, entries),
            )
        )

    def reorder_problems(self, ordered_ids: list[UUID]) -> bool:
        context = self._require_day()
        if context is None:
            return False

        def reorder() -> bool:
            self.services.problems.reorder(*context, ordered_ids)
            return True

        return self._call("Reorder problems", reorder) is True

    def add_task(
        self,
        title: str,
        *,
        category: TaskCategory = TaskCategory.CLINICAL,
        priority: ClinicalPriority = ClinicalPriority.ROUTINE,
        bucket: TaskBucket = TaskBucket.TODAY,
        carry_forward: bool = True,
    ) -> Task | None:
        if category is TaskCategory.CLINICAL:
            try:
                category = parse_task_input(title, category).category
            except ValueError:
                category = TaskCategory.CLINICAL
        if category is TaskCategory.HOUSEKEEPING:
            return self._add_general_task(title, priority)
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Add task",
                lambda: self.services.tasks.create(
                    *context,
                    title=title,
                    category=category,
                    priority=priority,
                    bucket=bucket,
                    carry_forward=carry_forward,
                ),
            )
        )

    def add_task_input(
        self, value: str, category: TaskCategory = TaskCategory.CLINICAL
    ) -> Task | None:
        """Parse compact entry grammar and persist its structured task and reminder."""
        try:
            task_input = parse_task_input(value, category, discard_invalid_reminder=True)
        except ValueError as error:
            self.error_raised.emit("Invalid task", str(error))
            return None
        task = self.add_task(
            task_input.title,
            category=task_input.category,
            priority=task_input.priority,
            bucket=task_input.bucket,
            carry_forward=task_input.carry_forward,
        )
        if task is None or task_input.reminder is None or is_general(task.patient_id):
            return task
        self._add_task_reminder(task, task_input)
        return task

    def add_board_task(
        self,
        title: str,
        *,
        category: TaskCategory,
        priority: ClinicalPriority = ClinicalPriority.ROUTINE,
        bucket: TaskBucket = TaskBucket.TODAY,
        carry_forward: bool = True,
    ) -> Task | None:
        """Add board work to the selected patient's newest hospital day.

        Housekeeping goes to the General pile and needs no selected patient.
        """
        if category is TaskCategory.HOUSEKEEPING:
            return self._add_general_task(title, priority)
        patient_id = self._require_patient()
        if patient_id is None:
            return None
        days = self.services.days.list(patient_id)
        if not days:
            self.error_raised.emit("Add task", "The selected patient has no hospital day.")
            return None
        if category is TaskCategory.CLINICAL:
            try:
                category = parse_task_input(title, category).category
            except ValueError:
                category = TaskCategory.CLINICAL
        return self._call(
            "Add board task",
            lambda: self.services.tasks.create(
                patient_id,
                days[-1].id,
                title=title,
                category=category,
                priority=priority,
                bucket=bucket,
                carry_forward=carry_forward,
            ),
        )

    def update_task(
        self,
        task_id: UUID,
        *,
        title: str,
        category: TaskCategory | None = None,
        priority: ClinicalPriority | None = None,
        bucket: TaskBucket | None = None,
        carry_forward: bool | None = None,
    ) -> tuple[Task, ...] | None:
        if category is TaskCategory.CLINICAL:
            try:
                category = parse_task_input(title, category).category
            except ValueError:
                category = TaskCategory.CLINICAL
        patient_id = self._require_patient()
        if patient_id is None:
            return None
        updated = self._call(
            "Edit task",
            lambda: self.services.tasks.update_from(
                patient_id,
                task_id,
                title=title,
                category=category,
                priority=priority,
                bucket=bucket,
                carry_forward=carry_forward,
            ),
        )
        if updated is not None and category is TaskCategory.HOUSEKEEPING:
            # Re-filing a patient task as housekeeping moves it to the General pile.
            self._call(
                "Move housekeeping to General",
                self.services.general_tasks.adopt_patient_housekeeping,
            )
        return updated

    def toggle_task(self, task: Task) -> object | None:
        if not self.flush_pending():
            return None
        patient_id = self._require_patient()
        if patient_id is None:
            return None
        if task.status.value == "completed":
            return self._call(
                "Reopen task", lambda: self.services.tasks.reopen_from(patient_id, task.id)
            )
        return self._call(
            "Complete task", lambda: self.services.tasks.complete_from(patient_id, task.id)
        )

    def toggle_board_task(self, row: TaskBoardRow) -> object | None:
        if not self.flush_pending():
            return None
        if is_general(row.patient_id):
            general = self.services.general_tasks
            if row.task.status in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}:
                return self._call("Reopen housekeeping", lambda: general.reopen(row.task.id))
            return self._call("Complete housekeeping", lambda: general.complete(row.task.id))
        if row.task.status in {
            TaskStatus.COMPLETED,
            TaskStatus.CANCELLED,
            TaskStatus.DEFERRED,
        }:
            return self._call(
                "Reopen board task",
                lambda: self.services.tasks.reopen_from(row.patient_id, row.task.id),
            )
        return self._call(
            "Complete board task",
            lambda: self.services.tasks.complete_from(row.patient_id, row.task.id),
        )

    def complete_digest_task(self, patient_id: UUID, task_id: UUID) -> object | None:
        """Complete a task selected directly from the hourly digest."""
        if not self.flush_pending():
            return None
        if is_general(patient_id):
            return self._call(
                "Complete housekeeping",
                lambda: self.services.general_tasks.complete(task_id),
            )
        return self._call(
            "Complete digest task",
            lambda: self.services.tasks.complete_from(patient_id, task_id),
        )

    def update_board_task(
        self,
        row: TaskBoardRow,
        *,
        title: str,
        category: TaskCategory,
        priority: ClinicalPriority,
        bucket: TaskBucket,
        carry_forward: bool,
    ) -> tuple[Task, ...] | None:
        if category is TaskCategory.CLINICAL:
            try:
                category = parse_task_input(title, category).category
            except ValueError:
                category = TaskCategory.CLINICAL
        if is_general(row.patient_id):
            return self._call(
                "Edit housekeeping",
                lambda: (
                    self.services.general_tasks.update(
                        row.task.id, title=title, priority=priority
                    ),
                ),
            )
        return self._call(
            "Edit board task",
            lambda: self.services.tasks.update_from(
                row.patient_id,
                row.task.id,
                title=title,
                category=category,
                priority=priority,
                bucket=bucket,
                carry_forward=carry_forward,
            ),
        )

    def delete_board_task_lineage(self, row: TaskBoardRow) -> int | None:
        if is_general(row.patient_id):
            general = self.services.general_tasks
            return self._call(
                "Delete housekeeping", _then(lambda: general.delete(row.task.id), 1)
            )
        return self._call(
            "Delete board task lineage",
            lambda: self.services.tasks.delete_lineage(row.patient_id, row.task.lineage_id),
        )

    def omit_diagnostic(self, task_id: UUID) -> tuple[Task, ...] | None:
        patient_id = self._require_patient()
        return (
            None
            if patient_id is None
            else self._call(
                "Omit pending diagnostic",
                lambda: self.services.tasks.omit_diagnostic_from(patient_id, task_id),
            )
        )

    def delete_task_lineage(self, lineage_id: UUID) -> int | None:
        patient_id = self._require_patient()
        return (
            None
            if patient_id is None
            else self._call(
                "Delete task lineage",
                lambda: self.services.tasks.delete_lineage(patient_id, lineage_id),
            )
        )

    def _add_general_task(self, title: str, priority: ClinicalPriority) -> Task | None:
        return self._call(
            "Add housekeeping",
            lambda: self.services.general_tasks.add(title, priority=priority),
        )

    def _add_task_reminder(self, task: Task, task_input: TaskInput) -> None:
        reminder = task_input.reminder
        if reminder is None:
            return
        if reminder.interval_minutes is not None:
            self._call(
                "Add task reminder",
                lambda: self.services.reminders.add_interval(
                    task.patient_id,
                    task.id,
                    interval_minutes=reminder.interval_minutes or 1,
                    message=task.title,
                ),
            )
        elif reminder.fixed_time is not None:
            self._call(
                "Add task reminder",
                lambda: self.services.reminders.add_fixed_time(
                    task.patient_id,
                    task.id,
                    fixed_time=reminder.fixed_time or time(),
                    message=task.title,
                ),
            )

    def add_device(
        self,
        device_type: DeviceType,
        location: str,
        placed_at: datetime | None,
        *,
        size: str | None = None,
    ) -> Device | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Add device",
                lambda: self.services.instrumentation.add(
                    *context,
                    device_type=device_type,
                    anatomical_location=location,
                    placed_at=placed_at,
                    size=size,
                ),
            )
        )

    def update_device(self, device_id: UUID, location: str) -> Device | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Edit device",
                lambda: self.services.instrumentation.update(
                    *context, device_id, anatomical_location=location
                ),
            )
        )

    def discontinue_device(self, device_id: UUID) -> Device | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Discontinue device",
                lambda: self.services.instrumentation.discontinue(*context, device_id),
            )
        )

    def replace_device_lines(self, lines: tuple[str, ...]) -> tuple[Device, ...] | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Update devices",
                lambda: self.services.instrumentation.replace_active_lines(*context, lines),
            )
        )

    def refresh_selected_instrumentation_in_soap(self) -> None:
        context = self._require_day()
        if context is not None:
            self._refresh_existing_soap_sections(*context, ("instrumentation",))

    def refresh_soap_diagnostics(self) -> None:
        """Project changed diagnostic text without refreshing unrelated SOAP regions."""
        context = self._require_day()
        if context is not None:
            self._refresh_existing_soap_sections(*context, ("diagnostics",))

    def save_soap(
        self,
        document_id: UUID | None,
        *,
        markdown_text: str | None = None,
        subjective: str = "",
        objective: str = "",
        assessment: str = "",
        plan: str = "",
        author: str = "Clinician",
        document_type: SOAPDocumentType = SOAPDocumentType.DAILY,
    ) -> SOAPDocument | None:
        context = self._require_day()
        if context is None:
            return None
        if document_id is None:
            config = self.settings()
            daytime_resident = config.soap_daytime_resident if config is not None else ""
            document = self._call(
                "Create SOAP",
                lambda: self.services.soap.create(
                    *context,
                    author=author,
                    document_type=document_type,
                    daytime_resident=daytime_resident,
                ),
            )
            if document is None:
                return None
            document_id = document.id
            if markdown_text == "":
                return document
        if markdown_text is not None:
            saved = self._call(
                "Save SOAP Markdown",
                lambda: self.services.soap.save_markdown(*context, document_id, markdown_text),
            )
            if saved is not None:
                self._announce_soap_sync()
            if saved is not None and saved.document_type in {
                SOAPDocumentType.ADMISSION,
                SOAPDocumentType.PROGRESS,
            }:
                companion_type = (
                    SOAPDocumentType.PROGRESS
                    if saved.document_type is SOAPDocumentType.ADMISSION
                    else SOAPDocumentType.ADMISSION
                )
                companion_key = (
                    "er-progress" if companion_type is SOAPDocumentType.PROGRESS else "er-apso"
                )
                if not self.has_pending_editor(companion_key):
                    day = self.selected_day()
                    companion = next(
                        (
                            item
                            for item in (day.soap_documents if day is not None else ())
                            if item.document_type is companion_type
                        ),
                        None,
                    )
                    if companion is not None:
                        self._call(
                            "Refresh companion ER document",
                            lambda: self.services.soap.refresh_markdown(
                                *context,
                                companion.id,
                                sections=("problems", "diagnostics"),
                            ),
                        )
            return saved
        return self._call(
            "Save SOAP",
            lambda: self.services.soap.update_sections(
                *context,
                document_id,
                subjective=subjective,
                objective=objective,
                assessment=assessment,
                plan=plan,
            ),
        )

    def _announce_soap_sync(self) -> None:
        """Tell the UI when a note save changed chart structure (may run off-thread)."""
        receipt = self.services.soap.last_sync_receipt()
        if receipt is None or receipt.receipt_id == self._announced_sync:
            return
        self._announced_sync = receipt.receipt_id
        self.soap_sync_applied.emit(receipt)

    def undo_soap_sync(self, receipt: SOAPSyncReceipt) -> bool:
        """Revert the chart changes from one note sync, keeping all typed text."""
        if not self.flush_pending():
            return False
        config = self.settings()
        resident = config.soap_daytime_resident if config is not None else ""
        undone = self._call(
            "Undo note sync",
            lambda: self.services.soap.undo_sync(
                receipt.receipt_id, daytime_resident=resident
            ),
        )
        if undone is None:
            return False
        self.soap_sync_cleared.emit()
        self.operation_status.emit(f"Undid note change: {undone.summary}")
        return True

    def undo_last_soap_sync(self) -> bool:
        """Revert the selected day's newest note sync, if it is still undoable."""
        if not self.flush_pending():
            return False
        receipt = self.services.soap.last_sync_receipt()
        if receipt is None or (receipt.patient_id, receipt.day_id) != (
            self.context.patient_id,
            self.context.hospital_day_id,
        ):
            self.operation_status.emit("No note change to undo for this patient and day")
            return False
        return self.undo_soap_sync(receipt)

    def dismiss_soap_sync(self, receipt: SOAPSyncReceipt) -> None:
        self.services.soap.dismiss_sync_receipt(receipt.receipt_id)
        self.soap_sync_cleared.emit()

    def refresh_soap(
        self,
        document_id: UUID,
        *,
        sections: tuple[str, ...] = (
            "meta",
            "one_liner",
            "problem_list",
            "physical_examination",
            "diagnostics",
            "treatment_changes",
            "instrumentation",
            "assessment",
            "staff",
        ),
    ) -> SOAPDocument | None:
        context = self._require_day()
        config = self.settings()
        daytime_resident = config.soap_daytime_resident if config is not None else ""
        return (
            None
            if context is None
            else self._call(
                "Refresh SOAP",
                lambda: self.services.soap.refresh_markdown(
                    *context,
                    document_id,
                    sections=sections,
                    daytime_resident=daytime_resident,
                ),
            )
        )

    def ensure_soap_markdown(self, document_id: UUID) -> SOAPDocument | None:
        """Upgrade an existing structured SOAP document when it is first opened."""
        context = self._require_day()
        config = self.settings()
        daytime_resident = config.soap_daytime_resident if config is not None else ""
        return (
            None
            if context is None
            else self._call(
                "Initialize SOAP Markdown",
                lambda: self.services.soap.ensure_markdown(
                    *context,
                    document_id,
                    daytime_resident=daytime_resident,
                ),
            )
        )

    def save_sandbox(self, sandbox_text: str) -> str | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Save Sandbox",
                lambda: self.services.sandbox.save(*context, sandbox_text),
            )
        )

    def preview_sandbox_tasks(self) -> SandboxExtractionPreview | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Preview Sandbox tasks",
                lambda: self.services.sandbox.preview(*context),
            )
        )

    def extract_sandbox_tasks(
        self, preview: SandboxExtractionPreview, line_numbers: tuple[int, ...]
    ) -> tuple[Task, ...] | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Extract Sandbox tasks",
                lambda: self.services.sandbox.extract(
                    *context,
                    expected_sandbox_text=preview.sandbox_text,
                    line_numbers=line_numbers,
                ),
            )
        )

    def synchronize_soap(self, document_id: UUID) -> HospitalDay | None:
        context = self._require_day()
        return (
            None
            if context is None
            else self._call(
                "Synchronize SOAP",
                lambda: self.services.soap.synchronize_to_day(
                    *context,
                    document_id,
                    section_mapping={
                        "objective": "physical_examination",
                        "assessment": "assessment",
                        "plan": "treatment_changes",
                    },
                ),
            )
        )

    def mark_editor_dirty(
        self,
        key: str,
        saver: Callable[[], None],
        *,
        base_values: dict[str, str] | Callable[[], dict[str, str]] | None = None,
        draft_values: dict[str, str] | Callable[[], dict[str, str]] | None = None,
        save_draft: Callable[[dict[str, str]], None] | None = None,
    ) -> None:
        draft_snapshot = (
            dict(draft_values() if callable(draft_values) else draft_values)
            if draft_values is not None
            else None
        )
        operation: Callable[[], None] = saver
        if save_draft is not None:
            draft_saver = save_draft

            def save_snapshot() -> None:
                draft_saver(dict(draft_snapshot or {}))

            operation = save_snapshot
        with self._pending_lock:
            self._pending_revision += 1
            self._pending_savers[key] = PendingEditorSave(
                self._pending_revision, operation,
                draft_snapshot if base_values is not None else None,
            )
        if (
            base_values is not None
            and draft_values is not None
            and self.context.patient_id is not None
        ):
            try:
                self.services.recovery.stage(
                    key=key,
                    patient_id=self.context.patient_id,
                    hospital_day_id=self.context.hospital_day_id,
                    base_values=base_values,
                    draft_values=draft_snapshot or {},
                )
            except ApplicationServiceError as error:
                self._logger.warning("Recovery staging failed: %s", error)
                self.error_raised.emit("Protect unsaved edits", str(error))
        was_dirty = self.context.is_dirty
        self.context.is_dirty = True
        if not was_dirty or self.context.save_status != "Save scheduled":
            self.context.save_status = "Save scheduled"
            self.save_status_changed.emit(self.context.save_status)
        if self._autosave is not None:
            self._autosave.mark_dirty()

    def commit_pending(self) -> None:
        with self._pending_lock:
            pending = dict(self._pending_savers)
        if not pending:
            self.context.is_dirty = False
            return
        self.context.save_status = "Saving"
        self.save_status_changed.emit("Saving")
        try:
            # SOAP is the broadest editor and can reverse-map every structured
            # section. Save it first, then let explicit structured drafts win their
            # own sections and refresh the canonical Markdown deterministically.
            save_priority = {
                "soap": 0,
                "er-apso": 0,
                "er-progress": 0,
                "patient-summary": 10,
                "problem-list": 20,
                "charting": 30,
                "instrumentation": 40,
            }
            ordered = sorted(
                pending.items(),
                key=lambda item: (save_priority.get(item[0], 50), item[1].revision),
            )
            for _key, pending_save in ordered:
                pending_save.operation()
        except Exception:
            self.context.save_status = "Save failed"
            self.save_status_changed.emit("Save failed")
            raise
        completed_keys: list[str] = []
        with self._pending_lock:
            for key, completed in pending.items():
                current = self._pending_savers.get(key)
                if current is not None and current.revision == completed.revision:
                    self._pending_savers.pop(key, None)
                    completed_keys.append(key)
            remaining = bool(self._pending_savers)
        for key in completed_keys:
            try:
                self.services.recovery.unstage(key)
            except ApplicationServiceError as error:
                self._logger.warning("Saved data but could not clear recovery entry: %s", error)
        self.context.is_dirty = remaining
        self.context.save_status = "Save scheduled" if remaining else "Saved"
        self.save_status_changed.emit(self.context.save_status)

    def editor_saved(self, key: str) -> None:
        """Clear an editor that was explicitly saved before its debounce fires."""
        with self._pending_lock:
            self._pending_savers.pop(key, None)
            remaining = bool(self._pending_savers)
        try:
            self.services.recovery.unstage(key)
        except ApplicationServiceError as error:
            self._logger.warning("Recovery unstaging failed: %s", error)
        self.context.is_dirty = remaining
        self.context.save_status = "Save scheduled" if remaining else "Saved"
        self.save_status_changed.emit(self.context.save_status)

    def has_pending_editor(self, key: str) -> bool:
        """Report whether an editor owns a draft that canonical refreshes must preserve."""
        with self._pending_lock:
            return key in self._pending_savers

    def flush_pending(self) -> bool:
        try:
            # A save uses a snapshot. Edits arriving during that save belong to a
            # newer revision and must finish before the caller changes context.
            # Bound the loop so a producer that continually queues work cannot
            # freeze a navigation action indefinitely.
            for _attempt in range(8):
                with self._pending_lock:
                    if not self._pending_savers and self._autosave is None:
                        return True
                if self._autosave is not None:
                    saved = self._autosave.save_now()
                    if not saved:
                        # An explicit save may have cleared the scheduler while
                        # an editor still owns a pending revision.
                        self.commit_pending()
                else:
                    self.commit_pending()
                with self._pending_lock:
                    if not self._pending_savers:
                        return True
        except Exception as error:
            self._present_unexpected("Save pending edits", error)
            return False
        with self._pending_lock:
            remaining = bool(self._pending_savers)
        if remaining:
            self._logger.warning("Context handoff blocked because newer editor revisions remain")
            self.error_raised.emit(
                "Save pending edits",
                "New edits arrived while saving. They remain pending; "
                "the patient and hospital day have not changed. Try saving again.",
            )
        return not remaining

    def shutdown(self) -> bool:
        try:
            if not self.flush_pending():
                self.services.recovery.flush()
                return False
            if self._autosave is not None:
                self._autosave.shutdown()
            else:
                self.commit_pending()
        except Exception as error:
            try:
                self.services.recovery.flush()
            except ApplicationServiceError:
                self._logger.exception("Recovery flush also failed during shutdown")
            self._present_unexpected("Close application", error)
            return False
        return True

    def prepare_recovery_exit(self) -> bool:
        """Release pending savers only after their exact drafts round-trip to disk."""
        with self._pending_lock:
            pending = dict(self._pending_savers)
        if not pending:
            return True
        supported = {
            "patient-summary", "problem-list", "charting", "instrumentation",
            "soap", "er-apso", "er-progress", "sandbox",
        }
        if not set(pending) <= supported or any(
            item.recovery_values is None for item in pending.values()
        ):
            self.error_raised.emit(
                "Draft exit unavailable",
                "Some pending edits do not have a supported recovery draft. "
                "The application remains open; keep editing, retry saving, "
                "or copy that text before closing.",
            )
            return False

        def preserve() -> bool:
            self.services.recovery.flush()
            snapshot = self.services.recovery.available()
            if snapshot is None or (
                snapshot.patient_id, snapshot.hospital_day_id
            ) != (self.context.patient_id, self.context.hospital_day_id):
                return False
            values = {entry.key: entry.values for entry in snapshot.entries}
            return all(values.get(key) == item.recovery_values for key, item in pending.items())

        if self._call("Save draft for exit", preserve) is not True:
            self.error_raised.emit(
                "Draft exit unavailable",
                "The pending draft could not be verified on disk. The application remains "
                "open so you can keep editing or copy the text.",
            )
            return False
        with self._pending_lock:
            if self._pending_savers != pending:
                self.error_raised.emit("Draft exit unavailable", "The draft changed; try again.")
                return False
            self._pending_savers.clear()
        self.context.is_dirty = False
        self.context.save_status = "Draft saved for recovery"
        self.save_status_changed.emit(self.context.save_status)
        return True

    def recent_slow_operations(
        self, *, threshold_seconds: float = 0.05
    ) -> tuple[OperationTiming, ...]:
        """Return bounded timing diagnostics for troubleshooting save latency."""
        with self._timing_lock:
            return tuple(
                sample
                for sample in self._operation_timings
                if sample.elapsed_seconds >= threshold_seconds
            )

    def recovery_snapshot(self) -> RecoverySnapshot | None:
        """Return the typed recovery snapshot through the standard error boundary."""
        return self._call("Load recovery draft", self.services.recovery.available)

    def recovery_conflicts(
        self,
        snapshot: RecoverySnapshot,
        current_values: dict[str, dict[str, str]],
    ) -> tuple[str, ...] | None:
        return self._call(
            "Check recovery draft",
            lambda: self.services.recovery.conflicting_entries(snapshot, current_values),
        )

    def discard_recovery(self) -> bool:
        def discard() -> bool:
            self.services.recovery.discard()
            return True

        return bool(self._call("Discard recovery draft", discard))

    def _require_patient(self) -> UUID | None:
        if self.context.patient_id is None:
            self.error_raised.emit("No patient selected", "Select a patient first.")
        return self.context.patient_id

    def _require_day(self) -> tuple[UUID, UUID] | None:
        patient_id = self._require_patient()
        if patient_id is None:
            return None
        if self.context.hospital_day_id is None:
            self.error_raised.emit("No hospital day selected", "Create or select a day first.")
            return None
        return patient_id, self.context.hospital_day_id

    def _call[T](self, action: str, operation: Callable[[], T]) -> T | None:
        """Run a service call silently; failures are reported, successes are not."""
        started = timing.perf_counter()
        try:
            result = operation()
        except ApplicationServiceError as error:
            self._logger.warning("%s failed: %s", action, error)
            self.error_raised.emit(action, str(error))
            return None
        except Exception as error:
            self._present_unexpected(action, error)
            return None
        elapsed = timing.perf_counter() - started
        sample = OperationTiming(action, elapsed, datetime.now())
        with self._timing_lock:
            self._operation_timings.append(sample)
        if elapsed >= 0.05:
            self._logger.info("Slow UI operation: %s took %.3f seconds", action, elapsed)
            self.performance_sample.emit(sample)
        return result

    def _present_unexpected(self, action: str, error: Exception) -> None:
        self._logger.exception("Unexpected presentation operation failure: %s", action)
        self.error_raised.emit(
            action,
            "The operation could not be completed. Existing saved data was protected.",
        )
