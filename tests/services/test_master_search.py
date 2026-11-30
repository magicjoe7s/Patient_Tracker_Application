"""Shortcuts, bounded synonym expansion, and evidence from saved chart text."""

from datetime import UTC, datetime

import pytest

from icu_patient_tracker.dialogs.search_help import evidence_html
from icu_patient_tracker.domain.enums import AdmissionStatus, CareMode
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.services.search_matching import match_patient
from icu_patient_tracker.services.search_query import SearchQueryError, parse_search_query
from icu_patient_tracker.services.search_service import SearchFilters, SearchService
from icu_patient_tracker.services.search_synonyms import MEDICAL_SYNONYMS
from tests.services.test_search_workflow import _SearchUnitOfWork


def _patient(text, *, name="Bailey Jones", mode=CareMode.ER, status=AdmissionStatus.DISCHARGED):
    patient = Patient(name, "Canine", care_mode=mode, admission_status=status, mrn="123456")
    start = datetime(2026, 10, 2, 8, tzinfo=UTC)
    day = HospitalDay(patient.id, start.date(), 1, start, assessment=text)
    patient.add_hospital_day(day)
    return patient


@pytest.mark.parametrize("abbreviation,phrase", [(g[0], g[1]) for g in MEDICAL_SYNONYMS])
def test_synonyms_work_in_both_directions_and_can_be_disabled(abbreviation, phrase):
    for stored, query in ((phrase, abbreviation), (abbreviation, phrase)):
        patient = _patient(stored)
        terms = parse_search_query(query)
        result = match_patient(patient, terms)
        assert result is not None
        rank, matches = result
        assert rank == 2
        assert matches[0].method == "synonym"
        assert matches[0].snippet == stored
        assert matches[0].source == "Assessment"
        assert matches[0].calendar_date == patient.hospital_days[0].calendar_date
        assert matches[0].hospital_day_id == patient.hospital_days[0].id
        assert match_patient(patient, terms, synonyms=False) is None


def test_shortcuts_and_literal_phrases_apply_to_the_requested_fields():
    patient = _patient("No evidence of acute kidney injury. Follow-up planned.")
    query = 'name:"Bailey Jones" id:123456 mode:er status:home species:canine assessment:AKI'
    matched = match_patient(patient, parse_search_query(query))
    assert matched is not None
    assert len(matched[1]) == 6
    assert "No evidence" in matched[1][-1].snippet
    assert match_patient(patient, parse_search_query("mode:icu")) is None
    assert match_patient(patient, parse_search_query("problem:AKI")) is None
    assert match_patient(patient, parse_search_query('assessment:"AKI"')) is None
    assert match_patient(patient, parse_search_query('assessment:"acute kidney injury"'))
    assert match_patient(patient, parse_search_query("mrn:123465")) is None


def test_synonym_expansion_is_not_applied_to_names_or_arbitrary_substrings():
    patient = _patient("Shaking; routine visit", name="Acute Kidney Injury")
    assert match_patient(patient, parse_search_query("name:AKI")) is None
    assert match_patient(patient, parse_search_query("assessment:AKI")) is None
    patient = _patient("CKD")
    assert match_patient(patient, parse_search_query("AKI")) is None


def test_evidence_reports_spelling_changes_and_escapes_chart_markup():
    patient = _patient('<script>alert("x")</script> acute kidney injry')
    match = match_patient(patient, parse_search_query("AKI"))
    assert match is not None
    assert match[0] == 3
    assert match[1][0].method == "synonym_similar"
    html = evidence_html(match[1])
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "background-color" in html
    assert "injry" in html


@pytest.mark.parametrize("query", [
    "mode:wards", "status:missing", "unknown:AKI", "name:", 'name:"Bailey', '"Bailey"Jones',
])
def test_invalid_shortcuts_are_actionable_errors(query):
    with pytest.raises(SearchQueryError):
        parse_search_query(query)


def test_service_ranks_literals_before_typos_and_synonyms_and_honors_dropdowns():
    patients = (_patient("acute kidney injury"), _patient("AKI"))
    service = SearchService(lambda: _SearchUnitOfWork(patients))
    results = service.search("assessment:AKI mode:ER")
    assert [r.id for r in results] == [patients[1].id, patients[0].id]
    assert [r.match_rank for r in results] == [0, 2]
    assert results[1].match_evidence[0].source == "Assessment"
    assert service.search("mode:ER", filters=SearchFilters(care_mode=CareMode.ICU)) == ()
