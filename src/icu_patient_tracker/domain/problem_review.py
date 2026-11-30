"""Shared eligibility and counts for day-specific problem relevance review."""

from icu_patient_tracker.domain.enums import CareMode
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient


def review_available(patient: Patient, day: HospitalDay) -> bool:
    return patient.care_mode is CareMode.ICU and day.problem_review_enabled


def pending_review_count(patient: Patient, day: HospitalDay | None = None) -> int:
    if day is None:
        day = patient.hospital_days[-1] if patient.hospital_days else None
    if day is None or not review_available(patient, day):
        return 0
    return sum(problem.needs_relevance_review for problem in day.problem_list.problems)
