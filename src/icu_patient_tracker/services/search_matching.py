"""Attributed search matches with literal, typo, and explicit synonym evidence."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from uuid import UUID

from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.services.search_query import MODES, STATUSES, SearchTerm
from icu_patient_tracker.services.search_synonyms import (
    is_medical_abbreviation,
    normalize_term,
    synonym_variants,
)
from icu_patient_tracker.utils.fuzzy_search import text_match_rank


@dataclass(frozen=True, slots=True)
class SearchSource:
    label: str
    text: str
    fields: tuple[str, ...] = ()
    clinical: bool = False
    problem_scope: bool = False
    calendar_date: date | None = None
    hospital_day_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class MatchEvidence:
    query: str
    variant: str
    method: str
    source: str
    snippet: str
    highlights: tuple[tuple[int, int], ...] = ()
    calendar_date: date | None = None
    hospital_day_id: UUID | None = None

    @property
    def description(self) -> str:
        detail = {
            "exact": "Literal match", "similar": "Similar spelling",
            "synonym": f"Synonym: {self.query} → {self.variant}",
            "synonym_similar": f"Synonym + similar spelling: {self.query} → {self.variant}",
            "filter": "Shortcut filter",
        }[self.method]
        when = f" · {self.calendar_date.isoformat()}" if self.calendar_date else ""
        return f"{detail} · {self.source}{when}"


def patient_search_sources(patient: Patient) -> tuple[SearchSource, ...]:
    sources = [
        SearchSource("Patient name", patient.name, ("name",)),
        SearchSource("MRN", patient.mrn or "", ("mrn",)),
        SearchSource("Species", patient.species, ("species",)),
        SearchSource("Breed", patient.breed or ""),
        SearchSource("One-liner", patient.one_line_summary, ("summary",), True),
        SearchSource("Patient details", " · ".join((
            patient.blood_type or "", patient.code_status.value,
            patient.admission_status.value, patient.acuity.value,
        ))),
    ]
    for day in patient.hospital_days:
        def add(
            label: str, text: str, fields: tuple[str, ...] = (),
            problem_scope: bool = False,
            *, day: HospitalDay = day,
        ) -> None:
            if text.strip():
                sources.append(SearchSource(
                    label, text.strip(), fields, True, problem_scope, day.calendar_date, day.id,
                ))

        add("Hospital day", f"{day.calendar_date.isoformat()} {day.label or ''} {day.acuity.value}")
        add("Clinical summary", day.clinical_summary, ("summary",))
        add("Assessment", day.assessment, ("assessment",), True)
        add("Sandbox", day.sandbox_text, ("sandbox",), True)
        add("Treatment changes", day.treatment_changes)
        add("Physical examination", day.physical_examination)
        add("Clinical team", f"{day.overnight_resident} {day.faculty}")
        for problem in day.problem_list.problems:
            add("Problem list", "\n".join((
                problem.title, problem.description, problem.assessment,
                problem.plan, problem.notes,
            )), ("problem",), True)
        for task in day.tasks:
            add("Task", "\n".join((
                task.title, task.description, task.assigned_to or "",
                task.category.value, task.bucket.value,
            )))
        for device in day.instrumentation.devices:
            add("Instrumentation", "\n".join((
                device.device_type.value.replace("_", " "), device.anatomical_location,
                device.size or "", device.notes, *device.complications,
            )))
        for document in day.soap_documents:
            for label, value in (
                ("SOAP note", document.markdown_text), ("SOAP subjective", document.subjective),
                ("SOAP objective", document.objective), ("SOAP plan", document.plan),
                ("SOAP author", document.author),
            ):
                add(label, value, ("soap",))
            add("SOAP assessment", document.assessment, ("soap", "assessment"), True)
    return tuple(source for source in sources if source.text.strip())


def medical_query_terms(terms: tuple[SearchTerm, ...]) -> tuple[SearchTerm, ...]:
    """Recognize a full unquoted medical phrase as well as its abbreviation."""
    merged = []
    index = 0
    while index < len(terms):
        current = terms[index]
        found = False
        if not current.literal and current.field == "text":
            for size in range(min(6, len(terms) - index), 1, -1):
                group = terms[index:index + size]
                value = " ".join(term.value for term in group)
                if (
                    all(t.field == "text" and not t.literal for t in group)
                    and synonym_variants(value)
                ):
                    merged.append(SearchTerm("text", value))
                    index += size
                    found = True
                    break
        if not found:
            merged.append(current)
            index += 1
    return tuple(merged)


def match_patient(
    patient: Patient, terms: tuple[SearchTerm, ...], *,
    problems_only: bool = False, synonyms: bool = True,
) -> tuple[int, tuple[MatchEvidence, ...]] | None:
    sources = patient_search_sources(patient)
    evidence = []
    rank = 0
    for term in medical_query_terms(terms) if synonyms else terms:
        if term.field in {"mode", "status"}:
            actual = patient.care_mode if term.field == "mode" else patient.admission_status
            expected = MODES[term.value.casefold()] if term.field == "mode" else STATUSES[
                term.value.casefold()
            ]
            if actual != expected:
                return None
            evidence.append(MatchEvidence(
                term.value, term.value, "filter", term.field.title(), actual.value,
            ))
            continue
        eligible = tuple(source for source in sources if (
            (term.field == "text" and (not problems_only or source.problem_scope))
            or term.field in source.fields
        ))
        best: tuple[int, MatchEvidence] | None = None
        alternatives = (term.value, *(synonym_variants(term.value)
                                     if synonyms and not term.literal else ()))
        for variant_index, variant in enumerate(alternatives):
            for source in eligible:
                if variant_index and not source.clinical:
                    continue
                score = _source_rank(source, variant, term.literal)
                if score is None:
                    continue
                score += 2 if variant_index else 0
                if best is None or score < best[0]:
                    method = ("exact", "similar", "synonym", "synonym_similar")[score]
                    snippet, highlights = _snippet(source.text, variant)
                    best = (score, MatchEvidence(
                        term.value, variant, method, source.label, snippet, highlights,
                        source.calendar_date, source.hospital_day_id,
                    ))
                if score == 0:
                    break
            if best is not None and best[0] == 0:
                break
        if best is None:
            return None
        rank = max(rank, best[0])
        evidence.append(best[1])
    return rank, tuple(evidence)


def _source_rank(source: SearchSource, value: str, literal: bool) -> int | None:
    if is_medical_abbreviation(value):
        return 0 if re.search(rf"\b{re.escape(value)}\b", source.text, re.IGNORECASE) else None
    if literal:
        return 0 if value.casefold() in source.text.casefold() else None
    # A full synonym phrase may contain punctuation differences in chart prose.
    rank = text_match_rank([source.text], value)
    if rank is None and len(value) >= 4 and value.isalpha() and "name" in source.fields:
        iterator = iter(source.text.casefold())
        return 1 if all(character in iterator for character in value.casefold()) else None
    return rank


def _snippet(text: str, value: str) -> tuple[str, tuple[tuple[int, int], ...]]:
    terms = normalize_term(value).split()
    spans = []
    for word in re.finditer(r"[^\W_]+", text):
        if any(
            word.group().casefold() == term if is_medical_abbreviation(term)
            else text_match_rank([word.group()], term) is not None
            for term in terms
        ):
            spans.append(word.span())
    center = spans[0][0] if spans else 0
    start = max(0, center - 65)
    end = min(len(text), max(center + 170, start + 235))
    prefix = "…" if start else ""
    snippet = prefix + text[start:end] + ("…" if end < len(text) else "")
    highlights = tuple(
        (a - start + len(prefix), min(b, end) - start + len(prefix))
        for a, b in spans if start <= a < end
    )
    return snippet, highlights
