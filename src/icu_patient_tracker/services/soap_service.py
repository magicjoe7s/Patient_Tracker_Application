"""Canonical SOAP Markdown authoring and conservative synchronization use cases."""

from __future__ import annotations

import pickle
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from icu_patient_tracker.domain.enums import (
    Acuity,
    CareMode,
    CodeStatus,
    DeviceStatus,
    SOAPDocumentType,
    TaskCategory,
    TaskStatus,
)
from icu_patient_tracker.domain.exceptions import DomainError
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.problem import Problem
from icu_patient_tracker.domain.soap_document import SOAPDocument
from icu_patient_tracker.persistence.exceptions import PersistenceError
from icu_patient_tracker.services.common import ServiceBase, UnitOfWorkFactory
from icu_patient_tracker.services.er_document_mapping import (
    ERDocumentMapper,
    ERProblemEntry,
    ERRenderContext,
    ParsedERDocument,
)
from icu_patient_tracker.services.events import (
    EventPublisher,
    HospitalDayChanged,
    InstrumentationChanged,
    PatientChanged,
    ProblemChanged,
    SOAPChanged,
    TaskChanged,
)
from icu_patient_tracker.services.exceptions import (
    InvalidOperationError,
    SOAPDocumentNotFoundError,
)
from icu_patient_tracker.services.instrumentation_service import (
    device_line,
    device_output_label,
    reconcile_instrumentation_lines,
)
from icu_patient_tracker.services.soap_mapping import (
    CanonicalSOAPMapper,
    ParsedSOAP,
    SOAPDiagnosticResult,
    SOAPRenderContext,
)
from icu_patient_tracker.services.soap_sync import (
    COALESCE_SECONDS,
    ER_REFRESH_SECTION_FOR_GROUP,
    REFRESH_SECTION_FOR_GROUP,
    SOAPSyncReceipt,
    applied_er_groups,
    applied_groups,
    changed_er_sections,
    changed_sections,
    describe_changes,
    merge_list_section,
    reactivate_problem,
    restore_structure,
    retire_problem_lineage,
    snapshot,
    split_structural,
    structural_fingerprint,
)
from icu_patient_tracker.services.task_service import reconcile_diagnostic_entries
from icu_patient_tracker.utils.diagnostic_text import DiagnosticTextEntry
from icu_patient_tracker.utils.identity_matching import match_lines
from icu_patient_tracker.utils.problem_list_text import normalized_problem_details


@dataclass(frozen=True, slots=True)
class SOAPTemplate:
    """Optional initial legacy structured fields retained for API compatibility."""

    subjective: str = ""
    objective: str = ""
    assessment: str = ""
    plan: str = ""


class SOAPService(ServiceBase):
    """Persist lossless Markdown while synchronizing only confidently recognized fields."""

    def __init__(
        self,
        unit_of_work_factory: UnitOfWorkFactory,
        publisher: EventPublisher | None = None,
        *,
        mapper: CanonicalSOAPMapper | None = None,
        er_mapper: ERDocumentMapper | None = None,
    ) -> None:
        super().__init__(unit_of_work_factory, publisher)
        self._mapper = mapper or CanonicalSOAPMapper()
        self._er_mapper = er_mapper or ERDocumentMapper()
        self._receipt_lock = threading.Lock()
        self._receipt: SOAPSyncReceipt | None = None

    def create(
        self,
        patient_id: UUID,
        day_id: UUID,
        *,
        author: str,
        document_type: SOAPDocumentType = SOAPDocumentType.DAILY,
        template: SOAPTemplate | None = None,
        daytime_resident: str = "",
    ) -> SOAPDocument:
        try:
            with self._unit_of_work_factory() as unit_of_work:
                patient = self._patient(unit_of_work, patient_id)
                day = self._day(patient, day_id)
                content = template or SOAPTemplate()
                document = SOAPDocument(
                    patient_id,
                    day_id,
                    document_type,
                    author,
                    subjective=content.subjective,
                    objective=content.objective,
                    assessment=content.assessment,
                    plan=content.plan,
                )
                document.update_markdown(
                    self._render(document_type, patient, day, daytime_resident)
                )
                document.set_problem_references(
                    tuple(problem.id for problem in day.problem_list.active_problems)
                )
                day.add_soap_document(document)
                unit_of_work.patients.save(patient)
        except DomainError as error:
            raise InvalidOperationError(str(error)) from error
        except PersistenceError as error:
            raise self._translate(error) from error
        self._publisher.publish(SOAPChanged(str(document.id), "created"))
        return document

    def get(self, patient_id: UUID, day_id: UUID, document_id: UUID) -> SOAPDocument:
        with self._unit_of_work_factory() as unit_of_work:
            day = self._day(self._patient(unit_of_work, patient_id), day_id)
            return self._document(day, document_id)

    def ensure_markdown(
        self,
        patient_id: UUID,
        day_id: UUID,
        document_id: UUID,
        *,
        daytime_resident: str = "",
    ) -> SOAPDocument:
        """Initialize missing Markdown or repair the former duplicate-day SOAP heading."""

        def ensure(document: SOAPDocument, patient: Patient, day: HospitalDay) -> None:
            if not document.markdown_text:
                document.update_markdown(
                    self._render(document.document_type, patient, day, daytime_resident)
                )
            elif not self._is_er_document(document.document_type):
                repaired = self._mapper.repair_heading(document.markdown_text)
                if repaired != document.markdown_text:
                    document.update_markdown(repaired)

        return self._mutate(patient_id, day_id, document_id, "markdown_initialized", ensure)

    def update_sections(
        self, patient_id: UUID, day_id: UUID, document_id: UUID, **sections: str
    ) -> SOAPDocument:
        return self._mutate(
            patient_id,
            day_id,
            document_id,
            "updated",
            lambda document, _patient, _day: document.update_sections(**sections),
        )

    def save_markdown(
        self, patient_id: UUID, day_id: UUID, document_id: UUID, markdown_text: str
    ) -> SOAPDocument:
        """Store Markdown exactly and reverse-map only the sections edited since last save.

        Free-text sections mirror silently. Structural changes (problems, devices,
        diagnostics, code status, acuity) are recorded in an undoable sync receipt.
        """
        parsed: ParsedSOAP | None = None
        parsed_er: ParsedERDocument | None = None
        restore_point: bytes | None = None
        fingerprint_before = ""
        groups: frozenset[str] = frozenset()
        conflicts: tuple[str, ...] = ()
        is_er = False

        def save(document: SOAPDocument, patient: Patient, day: HospitalDay) -> None:
            nonlocal parsed, parsed_er, restore_point, fingerprint_before, groups, is_er
            nonlocal conflicts
            previous = document.markdown_text
            is_er = self._is_er_document(document.document_type)
            document.update_markdown(markdown_text)
            if is_er:
                previous_er = (
                    self._er_mapper.parse(document.document_type, previous) if previous else None
                )
                parsed_er = changed_er_sections(
                    self._er_mapper.parse(document.document_type, markdown_text), previous_er
                )
                groups = applied_er_groups(parsed_er)
                if groups:
                    restore_point = snapshot(patient)
                    fingerprint_before = structural_fingerprint(patient, day.id)
                    parsed_er, conflicts = self._merge_er_with_chart(
                        document.document_type, parsed_er, previous_er, patient, day
                    )
                    self._synchronize_er(document, patient, day, parsed_er)
                return
            previous_parsed = self._mapper.parse(previous) if previous else None
            parsed = changed_sections(self._mapper.parse(markdown_text), previous_parsed)
            text_only, structural_only = split_structural(parsed)
            self._synchronize_recognized(document, patient, day, text_only)
            groups = applied_groups(structural_only)
            if groups:
                restore_point = snapshot(patient)
                fingerprint_before = structural_fingerprint(patient, day.id)
                structural_only, merge_notes = self._merge_with_chart(
                    structural_only, previous_parsed, patient, day
                )
                conflicts = merge_notes
                self._synchronize_recognized(document, patient, day, structural_only)

        document = self._mutate(patient_id, day_id, document_id, "markdown_saved", save)
        if restore_point is not None:
            self._record_receipt(
                patient_id,
                day_id,
                document_id,
                groups=groups,
                is_er=is_er,
                restore_point=restore_point,
                fingerprint_before=fingerprint_before,
                conflicts=conflicts,
            )
        if parsed is not None and (
            parsed.code_status is not None
            or parsed.one_liner is not None
            or parsed.clinical_trend is not None
        ):
            self._publisher.publish(PatientChanged(str(patient_id), "soap_patient_summary"))
        if parsed is not None and parsed.clinical_trend is not None:
            self._publisher.publish(HospitalDayChanged(str(day_id), "soap_acuity"))
        if (parsed is not None and parsed.problems is not None) or (
            parsed_er is not None and parsed_er.problems is not None
        ):
            self._publisher.publish(ProblemChanged(str(day_id), "soap_problem_list"))
        if parsed is not None and parsed.instrumentation is not None:
            self._publisher.publish(InstrumentationChanged(str(day_id), "soap_instrumentation"))
        if (parsed is not None and parsed.diagnostic_entries is not None) or (
            parsed_er is not None and parsed_er.diagnostics
        ):
            self._publisher.publish(TaskChanged(str(day_id), "soap_diagnostics"))
        return document

    def last_sync_receipt(self) -> SOAPSyncReceipt | None:
        """Return the newest undoable structural change made by a note save."""
        with self._receipt_lock:
            return self._receipt

    def dismiss_sync_receipt(self, receipt_id: UUID) -> None:
        with self._receipt_lock:
            if self._receipt is not None and self._receipt.receipt_id == receipt_id:
                self._receipt = None

    def undo_sync(
        self, receipt_id: UUID, *, daytime_resident: str = ""
    ) -> SOAPSyncReceipt:
        """Restore the chart structure from before a note sync; keep all typed text.

        Refused when anything structural changed after the sync, so Undo can never
        silently discard a later edit.
        """
        with self._receipt_lock:
            receipt = self._receipt
        if receipt is None or receipt.receipt_id != receipt_id:
            raise InvalidOperationError(
                "This note change can no longer be undone because a newer change replaced it."
            )

        def undo(document: SOAPDocument, patient: Patient, day: HospitalDay) -> None:
            if structural_fingerprint(patient, day.id) != receipt.after_fingerprint:
                raise InvalidOperationError(
                    "The chart changed after this note sync, so it can't be undone "
                    "automatically. Edit the problems, devices, or diagnostics directly."
                )
            before = receipt.restore_point()
            restore_structure(patient, before, day.id)
            valid = {problem.id for problem in day.problem_list.problems}
            before_day = next(item for item in before.hospital_days if item.id == day.id)
            previous_document = next(
                (item for item in before_day.soap_documents if item.id == document.id), None
            )
            if previous_document is not None:
                document.set_problem_references(
                    tuple(pid for pid in previous_document.problem_ids if pid in valid)
                )
            # Bring the note's synced sections back in line with the restored chart.
            try:
                if receipt.is_er:
                    er_sections = tuple(
                        sorted({ER_REFRESH_SECTION_FOR_GROUP[g] for g in receipt.groups})
                    )
                    markdown = self._er_mapper.refresh(
                        document.document_type,
                        document.markdown_text,
                        self._er_context(patient, day),
                        er_sections,
                    )
                else:
                    sections = tuple(
                        sorted(
                            {
                                REFRESH_SECTION_FOR_GROUP[group]
                                for group in receipt.groups
                                if group in REFRESH_SECTION_FOR_GROUP
                            }
                        )
                    )
                    markdown = self._mapper.refresh(
                        document.markdown_text,
                        self._context(patient, day, daytime_resident),
                        sections,
                    )
            except ValueError as error:
                raise InvalidOperationError(str(error)) from error
            document.update_markdown(markdown)

        self._mutate(
            receipt.patient_id, receipt.day_id, receipt.document_id, "markdown_refreshed", undo
        )
        with self._receipt_lock:
            if self._receipt is receipt:
                self._receipt = None
        patient_key, day_key = str(receipt.patient_id), str(receipt.day_id)
        self._publisher.publish(PatientChanged(patient_key, "soap_sync_undone"))
        self._publisher.publish(HospitalDayChanged(day_key, "soap_sync_undone"))
        self._publisher.publish(ProblemChanged(day_key, "soap_sync_undone"))
        self._publisher.publish(InstrumentationChanged(day_key, "soap_sync_undone"))
        self._publisher.publish(TaskChanged(day_key, "soap_sync_undone"))
        return receipt

    def _record_receipt(
        self,
        patient_id: UUID,
        day_id: UUID,
        document_id: UUID,
        *,
        groups: frozenset[str],
        is_er: bool,
        restore_point: bytes,
        fingerprint_before: str,
        conflicts: tuple[str, ...] = (),
    ) -> None:
        with self._unit_of_work_factory() as unit_of_work:
            after = self._patient(unit_of_work, patient_id)
        after_fingerprint = structural_fingerprint(after, day_id)
        now = datetime.now(UTC)
        with self._receipt_lock:
            last = self._receipt
            coalesce = (
                last is not None
                and last.document_id == document_id
                and last.day_id == day_id
                and last.after_fingerprint == fingerprint_before
                and (now - last.created_at).total_seconds() <= COALESCE_SECONDS
            )
            if coalesce and last is not None:
                # Typing "Sei", then "Seizures" across autosaves is one change, not two.
                restore_point = last.before
                groups = groups | last.groups
                conflicts = tuple(dict.fromkeys((*last.conflicts, *conflicts)))
            before = pickle.loads(restore_point)  # bytes produced by this process only
            changes = describe_changes(before, after, day_id)
            if not changes:
                if coalesce:
                    self._receipt = None
                return
            self._receipt = SOAPSyncReceipt(
                patient_id,
                day_id,
                document_id,
                changes,
                groups,
                is_er,
                restore_point,
                after_fingerprint,
                conflicts,
            )

    def _merge_with_chart(
        self,
        structural: ParsedSOAP,
        previous: ParsedSOAP | None,
        patient: Patient,
        day: HospitalDay,
    ) -> tuple[ParsedSOAP, tuple[str, ...]]:
        """Keep chart edits made since the note was last saved; report what collided."""
        if previous is None:
            return structural, ()
        chart = self._mapper.parse(self._mapper.render(self._context(patient, day, "")))
        notes: list[str] = []
        updates: dict[str, object] = {}
        if (
            structural.problems is not None
            and previous.problems is not None
            and chart.problems is not None
        ):
            merged, kept, removed = merge_list_section(
                structural.problems,
                previous.problems,
                chart.problems,
                lambda value: value.splitlines()[0] if value else "",
            )
            updates["problems"] = merged
            notes.extend(f"kept problem {title}" for title in kept)
            notes.extend(f"kept {title} removed" for title in removed)
        if (
            structural.instrumentation is not None
            and previous.instrumentation is not None
            and chart.instrumentation is not None
        ):
            merged_lines, kept, removed = merge_list_section(
                structural.instrumentation,
                previous.instrumentation,
                chart.instrumentation,
                lambda value: value,
            )
            updates["instrumentation"] = merged_lines
            notes.extend(f"kept device {line}" for line in kept)
            notes.extend(f"kept device {line} removed" for line in removed)
        for name, label in (("code_status", "code status"), ("clinical_trend", "status")):
            typed, base, current = (
                getattr(structural, name),
                getattr(previous, name),
                getattr(chart, name),
            )
            if (
                typed is not None
                and base is not None
                and current is not None
                and " ".join(base.split()) != " ".join(current.split())
                and " ".join(typed.split()) != " ".join(current.split())
            ):
                notes.append(f"{label} was {current.strip()}; the note's {typed.strip()} was used")
        if (
            structural.diagnostic_entries is not None
            and previous.diagnostic_entries is not None
            and previous.diagnostic_entries != chart.diagnostic_entries
        ):
            notes.append("diagnostics differed; the note's list was used")
        return replace(structural, **updates), tuple(notes)  # type: ignore[arg-type]

    def _merge_er_with_chart(
        self,
        document_type: SOAPDocumentType,
        parsed: ParsedERDocument,
        previous: ParsedERDocument | None,
        patient: Patient,
        day: HospitalDay,
    ) -> tuple[ParsedERDocument, tuple[str, ...]]:
        if previous is None or parsed.problems is None or previous.problems is None:
            return parsed, ()
        chart = self._er_mapper.parse(
            document_type,
            self._er_mapper.render(document_type, self._er_context(patient, day)),
        )
        if chart.problems is None:
            return parsed, ()
        merged, kept, removed = merge_list_section(
            parsed.problems, previous.problems, chart.problems, lambda entry: entry.title
        )
        notes = (
            *(f"kept problem {title}" for title in kept),
            *(f"kept {title} removed" for title in removed),
        )
        return ParsedERDocument(problems=merged, diagnostics=parsed.diagnostics), notes

    def refresh_markdown(
        self,
        patient_id: UUID,
        day_id: UUID,
        document_id: UUID,
        *,
        sections: tuple[str, ...],
        daytime_resident: str = "",
    ) -> SOAPDocument:
        """Refresh only named canonical regions, leaving every other byte untouched."""

        def refresh(document: SOAPDocument, patient: Patient, day: HospitalDay) -> None:
            try:
                if self._is_er_document(document.document_type):
                    markdown = self._er_mapper.refresh(
                        document.document_type,
                        document.markdown_text,
                        self._er_context(patient, day),
                        sections,
                    )
                else:
                    markdown = self._mapper.refresh(
                        document.markdown_text,
                        self._context(patient, day, daytime_resident),
                        sections,
                    )
            except ValueError as error:
                raise InvalidOperationError(str(error)) from error
            document.update_markdown(markdown)
            if "problem_list" in sections or "problems" in sections:
                document.set_problem_references(
                    tuple(problem.id for problem in day.problem_list.active_problems)
                )

        return self._mutate(patient_id, day_id, document_id, "markdown_refreshed", refresh)

    def set_emr_uploaded(
        self,
        patient_id: UUID,
        day_id: UUID,
        document_id: UUID,
        uploaded: bool,
    ) -> SOAPDocument:
        """Set document-owned EMR state and maintain the legacy day summary."""

        def update(document: SOAPDocument, _patient: Patient, day: HospitalDay) -> None:
            document.set_emr_uploaded(uploaded)
            if document.document_type is SOAPDocumentType.DAILY:
                day.set_emr_uploaded(uploaded)
            else:
                er_documents = {
                    item.document_type: item
                    for item in day.soap_documents
                    if self._is_er_document(item.document_type)
                }
                day.set_emr_uploaded(
                    all(
                        kind in er_documents and er_documents[kind].emr_uploaded
                        for kind in (
                            (SOAPDocumentType.ADMISSION,)
                            if _patient.care_mode is CareMode.ER
                            else (SOAPDocumentType.PROGRESS,)
                            if _patient.care_mode is CareMode.HOSPITALIST
                            else (SOAPDocumentType.ADMISSION, SOAPDocumentType.PROGRESS)
                        )
                    )
                )

        return self._mutate(patient_id, day_id, document_id, "emr_upload_state", update)

    @staticmethod
    def _is_er_document(document_type: SOAPDocumentType) -> bool:
        return document_type in {SOAPDocumentType.ADMISSION, SOAPDocumentType.PROGRESS}

    def _render(
        self,
        document_type: SOAPDocumentType,
        patient: Patient,
        day: HospitalDay,
        daytime_resident: str,
    ) -> str:
        if self._is_er_document(document_type):
            return self._er_mapper.render(document_type, self._er_context(patient, day))
        return self._mapper.render(self._context(patient, day, daytime_resident))

    @staticmethod
    def _er_context(patient: Patient, day: HospitalDay) -> ERRenderContext:
        return ERRenderContext(
            patient_name=patient.name,
            calendar_date=day.calendar_date,
            day_number=day.day_number,
            problems=tuple(
                ERProblemEntry(problem.title, problem.description, problem.assessment)
                for problem in day.problem_list.active_problems
            ),
            diagnostics=tuple(
                DiagnosticTextEntry(
                    task.title,
                    task.status is TaskStatus.COMPLETED,
                    task.diagnostic_result.result_text if task.diagnostic_result else "",
                )
                for task in day.tasks
                if task.category is TaskCategory.DIAGNOSTIC
                and task.status is not TaskStatus.CANCELLED
            ),
        )

    @staticmethod
    def _synchronize_er(
        document: SOAPDocument,
        patient: Patient,
        day: HospitalDay,
        parsed: ParsedERDocument,
    ) -> None:
        if parsed.problems is not None:
            active = list(day.problem_list.active_problems)
            unused = list(active)
            retained: list[Problem] = []
            matches = match_lines(
                [entry.title for entry in parsed.problems], active, lambda item: item.title
            )
            for entry, selected in zip(parsed.problems, matches, strict=True):
                if selected is None:
                    selected = reactivate_problem(patient, day, entry.title)
                    if selected is not None:
                        unused.append(selected)
                if selected is None:
                    selected = Problem(
                        patient.id,
                        day.id,
                        entry.title,
                        description=entry.differential,
                        assessment=entry.assessment,
                        ordering_position=len(day.problem_list.problems),
                    )
                    day.problem_list.add(selected)
                else:
                    unused.remove(selected)
                    selected.update_details(
                        title=entry.title,
                        description=(entry.differential if entry.differential else None),
                        assessment=(entry.assessment if entry.assessment else None),
                    )
                retained.append(selected)
            for omitted in unused:
                retire_problem_lineage(patient, day, omitted)
            others = [item for item in day.problem_list.problems if item not in retained]
            day.problem_list.reorder([item.id for item in (*retained, *others)])
            document.set_problem_references(tuple(item.id for item in retained))
        if parsed.diagnostics:
            reconcile_diagnostic_entries(patient, day, parsed.diagnostics)

    def refresh_from_day(
        self,
        patient_id: UUID,
        day_id: UUID,
        document_id: UUID,
        *,
        sections: tuple[str, ...] = ("objective", "assessment", "plan"),
    ) -> SOAPDocument:
        """Retain the Phase V structured refresh API alongside canonical Markdown."""
        allowed = {"subjective", "objective", "assessment", "plan"}
        if not sections or set(sections) - allowed:
            raise InvalidOperationError("SOAP refresh sections must be recognized and non-empty.")

        def refresh(document: SOAPDocument, _patient: Patient, day: HospitalDay) -> None:
            generated = self._generated_sections(day)
            document.update_sections(**{name: generated[name] for name in sections})
            if "assessment" in sections:
                document.set_problem_references(
                    tuple(problem.id for problem in day.problem_list.active_problems)
                )

        return self._mutate(patient_id, day_id, document_id, "refreshed", refresh)

    def synchronize_to_day(
        self,
        patient_id: UUID,
        day_id: UUID,
        document_id: UUID,
        *,
        section_mapping: dict[str, str],
    ) -> HospitalDay:
        targets = {"treatment_changes", "physical_examination", "assessment", "clinical_summary"}
        sources = {"subjective", "objective", "assessment", "plan"}
        if (
            not section_mapping
            or set(section_mapping) - sources
            or set(section_mapping.values()) - targets
        ):
            raise InvalidOperationError("SOAP synchronization mapping contains an unknown section.")
        try:
            with self._unit_of_work_factory() as unit_of_work:
                patient = self._patient(unit_of_work, patient_id)
                day = self._day(patient, day_id)
                document = self._document(day, document_id)
                changes = {
                    target: getattr(document, source) for source, target in section_mapping.items()
                }
                day.update_clinical_content(**changes)
                unit_of_work.patients.save(patient)
        except PersistenceError as error:
            raise self._translate(error) from error
        self._publisher.publish(SOAPChanged(str(document_id), "synchronized_to_day"))
        return day

    def _synchronize_recognized(
        self, document: SOAPDocument, patient: Patient, day: HospitalDay, parsed: ParsedSOAP
    ) -> None:
        if parsed.code_status is not None:
            code_status = self._parse_code_status(parsed.code_status)
            if code_status is not None:
                patient.update_summary(code_status=code_status)
        if parsed.clinical_trend is not None:
            acuity = self._parse_clinical_trend(parsed.clinical_trend)
            if acuity is not None:
                day.update_clinical_content(acuity=acuity)
                patient.update_summary(acuity=acuity)
        if parsed.one_liner is not None:
            patient.update_summary(one_line_summary=parsed.one_liner)
            document.subjective = parsed.one_liner
        physical_examination: str | None = None
        clinical_summary: str | None = None
        assessment: str | None = None
        treatment_changes: str | None = None
        if parsed.physical_examination is not None:
            physical_examination = parsed.physical_examination
            document.objective = parsed.physical_examination
        existing_diagnostics = {
            task.title.strip().casefold(): task
            for task in day.tasks
            if task.category is TaskCategory.DIAGNOSTIC
            and task.status is TaskStatus.COMPLETED
        }
        matched_plain_entries = tuple(
            entry
            for entry in parsed.diagnostic_plain_entries
            if entry.title.casefold() in existing_diagnostics
        )
        if parsed.diagnostic_summary is not None:
            matched_titles = {entry.title.casefold() for entry in matched_plain_entries}
            summary_entries = tuple(
                entry
                for entry in parsed.diagnostic_plain_entries
                if entry.title.casefold() not in matched_titles
            )
            clinical_summary = "\n".join(
                f"{entry.title}: {entry.result}" if entry.result else entry.title
                for entry in summary_entries
            )
        if parsed.assessment is not None:
            assessment = parsed.assessment
            document.assessment = parsed.assessment
        if parsed.treatment_changes is not None:
            treatment_changes = parsed.treatment_changes
            document.plan = parsed.treatment_changes
        mapped_values = physical_examination, clinical_summary, assessment, treatment_changes
        if any(value is not None for value in mapped_values):
            day.update_clinical_content(
                physical_examination=physical_examination,
                clinical_summary=clinical_summary,
                assessment=assessment,
                treatment_changes=treatment_changes,
            )
        if parsed.overnight_resident is not None or parsed.faculty is not None:
            day.update_soap_staff(
                overnight_resident=(
                    parsed.overnight_resident
                    if parsed.overnight_resident is not None
                    else day.overnight_resident
                ),
                faculty=parsed.faculty if parsed.faculty is not None else day.faculty,
            )
        self._synchronize_problem_titles(document, patient, day, parsed)
        if parsed.instrumentation is not None:
            reconcile_instrumentation_lines(day, parsed.instrumentation)
        if parsed.diagnostic_entries is not None or matched_plain_entries:
            checklist_entries = parsed.diagnostic_entries or ()
            completed_entries = tuple(
                DiagnosticTextEntry(entry.title, True, entry.result)
                for entry in matched_plain_entries
            )
            reconcile_diagnostic_entries(
                patient,
                day,
                checklist_entries + completed_entries,
            )

    @staticmethod
    def _synchronize_problem_titles(
        document: SOAPDocument, patient: Patient, day: HospitalDay, parsed: ParsedSOAP
    ) -> None:
        if parsed.problems is None:
            return
        existing_active = list(day.problem_list.active_problems)
        unused = list(existing_active)
        retained: list[Problem] = []
        # Match by title identity, not position, so inserting or reordering lines never
        # moves one problem's plan, assessment, or notes onto another problem.
        titles = [value.splitlines()[0] if value else "" for value in parsed.problems]
        matches = match_lines(titles, existing_active, lambda problem: problem.title)
        for value, matched in zip(parsed.problems, matches, strict=True):
            title, *detail_lines = value.splitlines()
            description = "\n".join(detail_lines)
            selected = matched
            if selected is None:
                revived = reactivate_problem(patient, day, title)
                if revived is not None:
                    revived.update_details(title=title, description=description)
                    retained.append(revived)
                    continue
            if selected is None:
                selected = Problem(
                    patient.id,
                    day.id,
                    title,
                    description=description,
                    ordering_position=len(day.problem_list.problems),
                )
                day.problem_list.add(selected)
                source = selected
                for later_day in patient.hospital_days:
                    if later_day.day_number <= day.day_number:
                        continue
                    occurrence = Problem(
                        patient.id,
                        later_day.id,
                        title,
                        description=description,
                        ordering_position=len(later_day.problem_list.problems),
                        lineage_id=selected.lineage_id,
                        source_problem_id=source.id,
                        occurrence_number=source.occurrence_number + 1,
                    )
                    later_day.problem_list.add(occurrence)
                    source = occurrence
                retained.append(selected)
                continue
            unused.remove(selected)
            for candidate_day in patient.hospital_days:
                if candidate_day.day_number < day.day_number:
                    continue
                for problem in candidate_day.problem_list.problems:
                    if problem.lineage_id == selected.lineage_id:
                        problem.update_details(title=title, description=description)
            retained.append(selected)
        # A problem removed from the note is resolved, not deleted, so its history,
        # plans, and assessments stay in the chart (typo lines with no history are
        # simply removed).
        for problem in unused:
            retire_problem_lineage(patient, day, problem)
        non_active = [problem for problem in day.problem_list.problems if problem not in retained]
        day.problem_list.reorder([problem.id for problem in (*retained, *non_active)])
        ordered_lineages = [problem.lineage_id for problem in retained]
        for later_day in patient.hospital_days:
            if later_day.day_number <= day.day_number:
                continue
            by_lineage = {
                problem.lineage_id: problem for problem in later_day.problem_list.problems
            }
            ordered = [by_lineage[lineage] for lineage in ordered_lineages if lineage in by_lineage]
            ordered.extend(
                problem
                for problem in later_day.problem_list.problems
                if problem.lineage_id not in ordered_lineages
            )
            later_day.problem_list.reorder([problem.id for problem in ordered])
        document.set_problem_references(tuple(problem.id for problem in retained))

    @staticmethod
    def _generated_sections(day: HospitalDay) -> dict[str, str]:
        devices = (
            ", ".join(
                f"{device.device_type.value}: {device.anatomical_location}"
                for device in day.instrumentation.devices
                if device.status is DeviceStatus.ACTIVE
            )
            or "None"
        )
        problems = (
            "\n".join(
                f"- {problem.title}: {problem.assessment}"
                if problem.assessment
                else f"- {problem.title}"
                for problem in day.problem_list.active_problems
            )
            or day.assessment
        )
        tasks = (
            "\n".join(
                f"- {task.title}"
                for task in day.tasks
                if task.status not in {TaskStatus.COMPLETED, TaskStatus.CANCELLED}
            )
            or day.treatment_changes
        )
        return {
            "subjective": day.clinical_summary,
            "objective": f"{day.physical_examination}\nActive devices: {devices}".strip(),
            "assessment": problems,
            "plan": tasks,
        }

    def _context(
        self, patient: Patient, day: HospitalDay, daytime_resident: str
    ) -> SOAPRenderContext:
        inherited_daytime_resident = self._previous_daytime_resident(patient, day)
        active_devices = tuple(
            device for device in day.instrumentation.devices if device.status is DeviceStatus.ACTIVE
        )
        instrumentation = tuple(f"- {device_line(device)}" for device in active_devices)
        output_labels: list[str] = []
        for device in active_devices:
            label = device_output_label(device)
            if label is not None and label not in output_labels:
                output_labels.append(label)
        return SOAPRenderContext(
            day_number=day.day_number,
            calendar_date=day.calendar_date,
            code_status=self._code_status(patient.code_status),
            clinical_trend=self._clinical_trend(day.acuity),
            interval_start_time="9a" if self._has_previous_day(patient, day) else "#INPUT#",
            hospitalization_day=self._next_hospitalization_day(patient, day),
            one_liner=patient.one_line_summary,
            problems=tuple(
                "\n".join(
                    (
                        problem.title,
                        *normalized_problem_details(problem.description),
                    )
                )
                for problem in day.problem_list.active_problems
            ),
            physical_examination=day.physical_examination,
            diagnostic_summary=day.clinical_summary,
            diagnostic_results=tuple(
                SOAPDiagnosticResult(
                    task.title,
                    task.diagnostic_result.result_text if task.diagnostic_result else "",
                    task.status is TaskStatus.COMPLETED,
                )
                for task in day.tasks
                if task.category is TaskCategory.DIAGNOSTIC
                and task.status is not TaskStatus.CANCELLED
            ),
            treatment_changes=day.treatment_changes,
            instrumentation=instrumentation,
            device_output_labels=tuple(output_labels),
            assessment=day.assessment,
            daytime_resident=daytime_resident.strip() or inherited_daytime_resident,
            overnight_resident=day.overnight_resident,
            faculty=day.faculty,
        )

    @staticmethod
    def _has_previous_day(patient: Patient, day: HospitalDay) -> bool:
        """Return whether the patient has a hospital day before the rendered day."""
        return any(candidate.id == day.id for candidate in patient.hospital_days[1:])

    def _next_hospitalization_day(self, patient: Patient, day: HospitalDay) -> int | None:
        """Increment the prior SOAP's hospitalized-day ordinal when one is available."""
        days = patient.hospital_days
        current_index = next(
            (index for index, candidate in enumerate(days) if candidate.id == day.id),
            None,
        )
        if current_index is None or current_index == 0:
            return None
        previous = days[current_index - 1]
        for document in reversed(previous.soap_documents):
            value = self._mapper.hospitalization_day(document.markdown_text)
            if value is not None:
                return value + 1
        return None

    def _previous_daytime_resident(self, patient: Patient, day: HospitalDay) -> str:
        """Carry the prior SOAP's daytime house officer when no setting overrides it."""
        days = patient.hospital_days
        current_index = next(
            (index for index, candidate in enumerate(days) if candidate.id == day.id),
            None,
        )
        if current_index is None or current_index == 0:
            return ""
        previous = days[current_index - 1]
        for document in reversed(previous.soap_documents):
            value = self._mapper.parse(document.markdown_text).daytime_resident
            if value:
                return value
        return ""

    @staticmethod
    def _clinical_trend(acuity: Acuity) -> str:
        return {
            Acuity.UNKNOWN: "#INPUT#",
            Acuity.STABLE: "stable",
            Acuity.WATCHER: "watcher",
            Acuity.UNSTABLE: "unstable",
            Acuity.CRITICAL: "critical",
        }[acuity]

    @staticmethod
    def _code_status(status: CodeStatus) -> str:
        return {
            CodeStatus.FULL_CODE: "CPR",
            CodeStatus.DO_NOT_RESUSCITATE: "DNR",
            CodeStatus.DVM_DISCRETION: "DVM Discretion",
            CodeStatus.DNR_ASSIST: "DNR with assist",
            CodeStatus.LIMITED: "Limited",
            CodeStatus.UNKNOWN: "Unknown",
        }[status]

    @staticmethod
    def _parse_code_status(value: str) -> CodeStatus | None:
        return {
            "cpr": CodeStatus.FULL_CODE,
            "dnr": CodeStatus.DO_NOT_RESUSCITATE,
            "dvm discretion": CodeStatus.DVM_DISCRETION,
            "dnr with assist": CodeStatus.DNR_ASSIST,
            "dnr assist": CodeStatus.DNR_ASSIST,
            "dnr-assist": CodeStatus.DNR_ASSIST,
            "full code": CodeStatus.FULL_CODE,
            "do not resuscitate": CodeStatus.DO_NOT_RESUSCITATE,
            "limited": CodeStatus.LIMITED,
            "unknown": CodeStatus.UNKNOWN,
        }.get(" ".join(value.split()).casefold())

    @staticmethod
    def _parse_clinical_trend(value: str) -> Acuity | None:
        return {
            "stable": Acuity.STABLE,
            "watcher": Acuity.WATCHER,
            "unstable": Acuity.UNSTABLE,
            "critical": Acuity.CRITICAL,
            "unknown": Acuity.UNKNOWN,
        }.get(" ".join(value.split()).casefold())

    def _mutate(
        self,
        patient_id: UUID,
        day_id: UUID,
        document_id: UUID,
        operation: str,
        action: Callable[[SOAPDocument, Patient, HospitalDay], None],
    ) -> SOAPDocument:
        try:
            with self._unit_of_work_factory() as unit_of_work:
                patient = self._patient(unit_of_work, patient_id)
                day = self._day(patient, day_id)
                document = self._document(day, document_id)
                action(document, patient, day)
                # Removed problems must not leave dangling references in another
                # note type retained after a care-mode transfer.
                for candidate_day in patient.hospital_days:
                    valid_ids = {p.id for p in candidate_day.problem_list.problems}
                    for note in candidate_day.soap_documents:
                        references = tuple(pid for pid in note.problem_ids if pid in valid_ids)
                        if references != note.problem_ids:
                            note.set_problem_references(references)
                unit_of_work.patients.save(patient)
        except DomainError as error:
            raise InvalidOperationError(str(error)) from error
        except PersistenceError as error:
            raise self._translate(error) from error
        self._publisher.publish(SOAPChanged(str(document_id), operation))
        return document

    @staticmethod
    def _document(day: HospitalDay, document_id: UUID) -> SOAPDocument:
        for document in day.soap_documents:
            if document.id == document_id:
                return document
        raise SOAPDocumentNotFoundError(f"SOAP document {document_id} was not found.")
