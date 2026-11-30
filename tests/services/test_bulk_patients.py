"""Bulk admissions must persist together without duplicating existing charts."""

import pytest

from icu_patient_tracker.domain.enums import AdmissionStatus, CareMode, CodeStatus
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.events import RecordingEventPublisher
from icu_patient_tracker.services.exceptions import InvalidOperationError
from icu_patient_tracker.services.patient_service import NewPatientEntry, PatientService


def test_bulk_admission_persists_fields_days_order_and_events(database_manager: DatabaseManager):
    publisher = RecordingEventPublisher()
    service = PatientService(database_manager.unit_of_work, publisher)
    original = service.create(name="Existing", species="Canine")
    entries = (
        NewPatientEntry("ICU patient", "000001", "Canine", CodeStatus.FULL_CODE, CareMode.ICU),
        NewPatientEntry(
            "ER patient", "000002", "Feline", CodeStatus.DO_NOT_RESUSCITATE, CareMode.ER
        ),
        NewPatientEntry("Inpatient", None, "Canine", CodeStatus.UNKNOWN, CareMode.HOSPITALIST),
    )
    patients = service.create_many(entries)
    assert [p.id for p in service.list()] == [original.id, *(p.id for p in patients)]
    for index, (patient, entry) in enumerate(zip(patients, entries, strict=True), 1):
        loaded = service.get(patient.id)
        assert (loaded.name, loaded.mrn, loaded.species, loaded.code_status, loaded.care_mode) == (
            entry.name,
            entry.mrn,
            entry.species,
            entry.code_status,
            entry.care_mode,
        )
        assert loaded.active_order == index
        assert loaded.admission_status is AdmissionStatus.ADMITTED
        assert len(loaded.hospital_days) == 1
        assert loaded.hospital_days[0].day_number == 1
    assert len(publisher.events) == 4


@pytest.mark.parametrize("failure", ["existing", "repeated", "invalid"])
def test_bad_batch_saves_nothing_and_emits_no_events(
    database_manager: DatabaseManager, failure: str
):
    publisher = RecordingEventPublisher()
    service = PatientService(database_manager.unit_of_work, publisher)
    original = service.create(name="Existing", mrn="000001", species="Canine")
    service.change_status(original.id, AdmissionStatus.DISCHARGED)
    before_events = len(publisher.events)
    bad = {
        "existing": NewPatientEntry("Duplicate", "000001", "Feline"),
        "repeated": NewPatientEntry("Duplicate", "000002", "Feline"),
        "invalid": NewPatientEntry(" ", "000003", "Feline"),
    }[failure]
    with pytest.raises(InvalidOperationError):
        service.create_many((NewPatientEntry("Valid", "000002", "Canine"), bad))
    assert [p.id for p in service.list()] == [original.id]
    assert len(publisher.events) == before_events
