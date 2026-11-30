"""Read cache for patient aggregates: freshness and isolation guarantees."""

from icu_patient_tracker.persistence.aggregate_cache import AggregateCache
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.problem_service import ProblemService


def test_cache_hits_return_independent_copies(database_manager: DatabaseManager) -> None:
    patients = PatientService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    first = patients.get(patient.id)
    first.update_summary(one_line_summary="mutated in memory only")
    second = patients.get(patient.id)
    assert second.one_line_summary == ""
    assert second is not first


def test_committed_write_is_visible_on_next_read(database_manager: DatabaseManager) -> None:
    patients = PatientService(database_manager.unit_of_work)
    problems = ProblemService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    day = patients.get(patient.id).hospital_days[-1]
    patients.get(patient.id)  # warm the cache
    problems.add(patient.id, day.id, title="AKI")
    assert [problem.title for problem in problems.list(patient.id, day.id)] == ["AKI"]
    patients.update_summary(patient.id, name="Bella Renamed")
    assert patients.get(patient.id).name == "Bella Renamed"


def test_failed_write_does_not_poison_cache(database_manager: DatabaseManager) -> None:
    patients = PatientService(database_manager.unit_of_work)
    patient = patients.create(name="Bella", species="Canine")
    patients.get(patient.id)
    try:
        with database_manager.unit_of_work() as unit_of_work:
            loaded = unit_of_work.patients.get(patient.id)
            loaded.update_summary(one_line_summary="never committed")
            unit_of_work.patients.save(loaded)
            raise RuntimeError("abort")
    except RuntimeError:
        pass
    assert patients.get(patient.id).one_line_summary == ""


def test_cache_is_bypassed_while_a_commit_is_in_flight() -> None:
    cache = AggregateCache()
    assert cache.generation == 0
    cache.begin_write()
    assert cache.generation is None
    cache.end_write()
    assert cache.generation is not None


def test_stale_put_is_rejected() -> None:
    from icu_patient_tracker.domain.patient import Patient

    cache = AggregateCache()
    token = cache.generation
    patient = Patient(name="Bella", species="Canine")
    cache.invalidate()
    cache.put(patient, token)
    assert cache.get(patient.id) is None
    cache.put(patient, cache.generation)
    assert cache.get(patient.id) is not None
