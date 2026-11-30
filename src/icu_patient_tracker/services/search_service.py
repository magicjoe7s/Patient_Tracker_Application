"""Cross-aggregate patient search and stable result sorting."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from enum import StrEnum
from uuid import UUID

from icu_patient_tracker.domain.enums import (
    Acuity,
    AdmissionStatus,
    CareMode,
    SOAPDocumentType,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.problem_review import pending_review_count
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.persistence.sqlalchemy_patient_repository import PatientOverview
from icu_patient_tracker.services.common import ServiceBase, UnitOfWorkFactory
from icu_patient_tracker.services.events import EventPublisher
from icu_patient_tracker.services.search_matching import MatchEvidence, match_patient
from icu_patient_tracker.services.search_query import parse_search_query


class SearchSort(StrEnum):
    """Supported deterministic patient result orders."""

    MANUAL = "manual"
    NAME = "name"
    ACUITY = "acuity"
    STATUS = "status"
    TRIAGE = "triage"


class SearchView(StrEnum):
    """Reference-compatible derived census filters."""

    ALL_ACTIVE = "all_active"
    NEEDS_ATTENTION = "needs_attention"
    NO_TODAY = "no_today"
    PENDING_DIAGNOSTIC = "pending_diagnostic"
    OPEN_TODOS = "open_todos"
    CRITICAL_WATCHER = "critical_watcher"


@dataclass(frozen=True, slots=True)
class SearchFilters:
    status: AdmissionStatus | None = None
    acuity: Acuity | None = None
    view: SearchView = SearchView.ALL_ACTIVE
    missing_today: bool = False
    has_open_tasks: bool = False
    pending_diagnostic: bool = False
    problems_only: bool = False
    care_mode: CareMode | None = None
    medical_synonyms: bool = True


@dataclass(frozen=True, slots=True)
class SearchResult:
    patient_id: UUID
    mrn: str | None
    name: str
    species: str
    status: AdmissionStatus
    acuity: Acuity
    summary: str
    soap_uploaded: bool
    pending_problem_reviews: int = 0
    care_mode: CareMode = CareMode.ICU
    match_rank: int = 0
    problem_preview: str = ""
    problem_day: str = ""
    match_evidence: tuple[MatchEvidence, ...] = ()
    open_todos: int = 0
    pending_diagnostics: int = 0
    overdue_tasks: int = 0
    arrived_at: datetime | None = None

    @property
    def id(self) -> UUID:
        """Retain the patient identity name used by census consumers."""
        return self.patient_id

    @property
    def admission_status(self) -> AdmissionStatus:
        """Retain the patient-facing status name used by census consumers."""
        return self.status


ACUITY_RANK = {
    Acuity.CRITICAL: 0,
    Acuity.UNSTABLE: 1,
    Acuity.WATCHER: 2,
    Acuity.STABLE: 3,
    Acuity.UNKNOWN: 4,
}
# Patients without an arrival time sort after everyone who has one.
_LATEST_ARRIVAL = datetime.max.replace(tzinfo=UTC)


def triage_key(acuity: Acuity, arrived_at: datetime | None, name: str, identity: UUID) -> tuple[
    int, datetime, str, str
]:
    """Sickest first, then longest waiting since the latest visit or day started."""
    return (ACUITY_RANK[acuity], arrived_at or _LATEST_ARRIVAL, name.casefold(), str(identity))


@dataclass(frozen=True, slots=True)
class _TaskCounts:
    open_todos: int = 0
    pending_diagnostics: int = 0
    overdue_tasks: int = 0


def latest_day_task_counts(patient: Patient, now: datetime | None = None) -> _TaskCounts:
    """Count open work on the newest hospital day, matching the census overview query."""
    if not patient.hospital_days:
        return _TaskCounts()
    latest = max(patient.hospital_days, key=lambda day: day.calendar_date)
    reference = now or datetime.now(UTC)
    open_tasks = [
        task
        for task in latest.tasks
        if task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
    ]
    return _TaskCounts(
        open_todos=sum(task.category is TaskCategory.CLINICAL for task in open_tasks),
        pending_diagnostics=sum(task.category is TaskCategory.DIAGNOSTIC for task in open_tasks),
        overdue_tasks=sum(
            task.due_at is not None and task.due_at < reference for task in open_tasks
        ),
    )


def latest_note_uploaded(patient: Patient) -> bool:
    """Whether the newest day's note is in the EMR, matching the census overview query."""
    if not patient.hospital_days:
        return False
    latest = max(patient.hospital_days, key=lambda day: day.calendar_date)
    if patient.care_mode is CareMode.ICU:
        return latest.emr_uploaded
    kind = (
        SOAPDocumentType.ADMISSION
        if patient.care_mode is CareMode.ER
        else SOAPDocumentType.PROGRESS
    )
    return any(
        item.document_type is kind and item.emr_uploaded for item in latest.soap_documents
    )


def latest_arrival(patient: Patient) -> datetime | None:
    if not patient.hospital_days:
        return None
    return max(patient.hospital_days, key=lambda day: day.calendar_date).start_at


class SearchService(ServiceBase):
    """Search clinical aggregates without leaking persistence records."""

    def __init__(
        self,
        unit_of_work_factory: UnitOfWorkFactory,
        publisher: EventPublisher | None = None,
        *,
        today: Callable[[], date] | None = None,
    ) -> None:
        super().__init__(unit_of_work_factory, publisher)
        self._today = today or date.today

    def search(
        self,
        query: str = "",
        *,
        filters: SearchFilters | None = None,
        sort: SearchSort = SearchSort.MANUAL,
    ) -> tuple[SearchResult, ...]:
        criteria = filters or SearchFilters()
        normalized = query.strip().casefold()
        terms = parse_search_query(query)
        if self._can_use_overviews(normalized, criteria):
            with self._unit_of_work_factory() as unit_of_work:
                overviews = unit_of_work.patients.list_overviews(status=criteria.status)
            return self._overview_results(overviews, criteria, sort)
        with self._unit_of_work_factory() as unit_of_work:
            patients = unit_of_work.patients.list(status=criteria.status)
        ranks: dict[UUID, int] = {}
        evidence: dict[UUID, tuple[MatchEvidence, ...]] = {}
        selected = []
        for patient in patients:
            if not self._matches_filters(patient, criteria):
                continue
            match = match_patient(
                patient, terms, problems_only=criteria.problems_only,
                synonyms=criteria.medical_synonyms,
            )
            if match is not None:
                ranks[patient.id], evidence[patient.id] = match
                selected.append(patient)
        acuity_rank = ACUITY_RANK
        keys = {
            SearchSort.MANUAL: lambda p: (
                ranks[p.id], p.active_order, p.name.casefold(), str(p.id),
            ),
            SearchSort.NAME: lambda p: (p.name.casefold(), str(p.id)),
            SearchSort.ACUITY: lambda p: (
                acuity_rank[self._current_acuity(p)],
                p.name.casefold(),
                str(p.id),
            ),
            SearchSort.STATUS: lambda p: (
                p.admission_status.value,
                p.name.casefold(),
                str(p.id),
            ),
            SearchSort.TRIAGE: lambda p: (
                ranks[p.id],
                *triage_key(self._current_acuity(p), latest_arrival(p), p.name, p.id),
            ),
        }
        selected.sort(key=keys[sort])
        counts = {p.id: latest_day_task_counts(p) for p in selected}
        return tuple(
            SearchResult(
                p.id,
                p.mrn,
                p.name,
                p.species,
                p.admission_status,
                self._current_acuity(p),
                p.one_line_summary,
                latest_note_uploaded(p),
                pending_review_count(p),
                p.care_mode,
                ranks[p.id],
                match_evidence=evidence[p.id],
                open_todos=counts[p.id].open_todos,
                pending_diagnostics=counts[p.id].pending_diagnostics,
                overdue_tasks=counts[p.id].overdue_tasks,
                arrived_at=latest_arrival(p),
            )
            for p in selected
        )

    @staticmethod
    def _can_use_overviews(query: str, filters: SearchFilters) -> bool:
        return (
            not query
            and filters.view is SearchView.ALL_ACTIVE
            and not filters.missing_today
            and not filters.has_open_tasks
            and not filters.pending_diagnostic
        )

    @staticmethod
    def _overview_results(
        overviews: tuple[PatientOverview, ...],
        filters: SearchFilters,
        sort: SearchSort,
    ) -> tuple[SearchResult, ...]:
        selected = [
            item for item in overviews
            if (filters.acuity is None or item.acuity is filters.acuity)
            and (filters.care_mode is None or item.care_mode is filters.care_mode)
        ]
        acuity_rank = ACUITY_RANK
        keys = {
            SearchSort.MANUAL: lambda item: (
                item.active_order,
                item.name.casefold(),
                str(item.id),
            ),
            SearchSort.NAME: lambda item: (item.name.casefold(), str(item.id)),
            SearchSort.ACUITY: lambda item: (
                acuity_rank[item.acuity],
                item.name.casefold(),
                str(item.id),
            ),
            SearchSort.STATUS: lambda item: (
                item.admission_status.value,
                item.name.casefold(),
                str(item.id),
            ),
            SearchSort.TRIAGE: lambda item: triage_key(
                item.acuity, item.arrived_at, item.name, item.id
            ),
        }
        selected.sort(key=keys[sort])
        return tuple(
            SearchResult(
                item.id,
                item.mrn,
                item.name,
                item.species,
                item.admission_status,
                item.acuity,
                item.one_line_summary,
                item.soap_uploaded,
                item.pending_problem_reviews,
                item.care_mode,
                open_todos=item.open_todos,
                pending_diagnostics=item.pending_diagnostics,
                overdue_tasks=item.overdue_tasks,
                arrived_at=item.arrived_at,
            )
            for item in selected
        )

    def preview(self, patient_id: UUID) -> tuple[SearchResult, ...]:
        """Read one chart for a preview without changing application selection."""
        with self._unit_of_work_factory() as unit_of_work:
            patient = unit_of_work.patients.get(patient_id)
        latest = max(patient.hospital_days, key=lambda day: day.calendar_date, default=None)
        problems = ""
        if latest is not None:
            problems = "\n".join(
                f"• {problem.title} [{problem.status.value.title()}]"
                + (f"\n  {problem.description}" if problem.description else "")
                for problem in latest.problem_list.problems
            )
        return (SearchResult(
            patient.id, patient.mrn, patient.name, patient.species,
            patient.admission_status, self._current_acuity(patient),
            patient.one_line_summary, latest_note_uploaded(patient),
            care_mode=patient.care_mode, problem_preview=problems,
            problem_day=latest.calendar_date.isoformat() if latest else "",
        ),)

    def _matches_filters(self, patient: Patient, filters: SearchFilters) -> bool:
        if filters.care_mode is not None and patient.care_mode is not filters.care_mode:
            return False
        if filters.status is not None and patient.admission_status is not filters.status:
            return False
        acuity = self._current_acuity(patient)
        if filters.acuity is not None and acuity is not filters.acuity:
            return False
        latest = patient.hospital_days[-1] if patient.hospital_days else None
        tasks = self._authoritative_tasks(patient)
        missing_today = patient.admission_status is AdmissionStatus.ADMITTED and (
            latest is None or latest.calendar_date != self._today()
        )
        open_todos = any(
            task.category is TaskCategory.CLINICAL
            and task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
            for task in tasks
        )
        pending_diagnostic = any(
            task.category is TaskCategory.DIAGNOSTIC
            and task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
            for task in tasks
        )
        if filters.missing_today and not missing_today:
            return False
        if filters.has_open_tasks and not any(
            t.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED} for t in tasks
        ):
            return False
        if filters.pending_diagnostic and not pending_diagnostic:
            return False
        return {
            SearchView.ALL_ACTIVE: True,
            SearchView.NEEDS_ATTENTION: (
                open_todos
                or pending_diagnostic
                or missing_today
                or acuity in {Acuity.CRITICAL, Acuity.UNSTABLE, Acuity.WATCHER}
            ),
            SearchView.NO_TODAY: missing_today,
            SearchView.PENDING_DIAGNOSTIC: pending_diagnostic,
            SearchView.OPEN_TODOS: open_todos,
            SearchView.CRITICAL_WATCHER: acuity
            in {Acuity.CRITICAL, Acuity.UNSTABLE, Acuity.WATCHER},
        }[filters.view]

    @staticmethod
    def _current_acuity(patient: Patient) -> Acuity:
        latest = patient.hospital_days[-1] if patient.hospital_days else None
        return latest.acuity if latest is not None else patient.acuity

    @staticmethod
    def _authoritative_tasks(patient: Patient) -> tuple[Task, ...]:
        newest: dict[UUID, Task] = {}
        for day in patient.hospital_days:
            for task in day.tasks:
                current = newest.get(task.lineage_id)
                if current is None or task.occurrence_number > current.occurrence_number:
                    newest[task.lineage_id] = task
        return tuple(newest.values())

