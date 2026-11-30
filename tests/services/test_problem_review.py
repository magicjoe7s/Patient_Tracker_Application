"""Daily review persistence, clinical lineage, migration, and snapshot compatibility."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from icu_patient_tracker.domain.enums import CareMode, ProblemStatus
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.problem import Problem
from icu_patient_tracker.domain.problem_review import pending_review_count
from icu_patient_tracker.persistence.backup import BackupManager
from icu_patient_tracker.persistence.clinical_payload import decode_patient, encode_patient
from icu_patient_tracker.persistence.exceptions import TransactionError
from icu_patient_tracker.persistence.migration_manager import MigrationManager
from icu_patient_tracker.persistence.sqlalchemy_patient_repository import (
    SqlAlchemyPatientRepository,
)
from icu_patient_tracker.services.exceptions import ApplicationServiceError, InvalidOperationError
from icu_patient_tracker.services.hospital_day_service import HospitalDayService
from icu_patient_tracker.services.problem_service import ProblemService
from icu_patient_tracker.services.search_service import SearchService

START = datetime(2026, 10, 24, 8, tzinfo=UTC)


def make_case(database, mode=CareMode.ICU):
    patient = Patient("Bella", "Canine", care_mode=mode)
    first = HospitalDay(patient.id, START.date(), 1, START)
    first.problem_list.add(Problem(patient.id, first.id, "Anemia", description="Follow PCV"))
    first.problem_list.add(Problem(patient.id, first.id, "Hypotension", ordering_position=1))
    patient.add_hospital_day(first)
    with database.unit_of_work() as unit:
        unit.patients.add(patient)
    days = HospitalDayService(database.unit_of_work)
    second = days.create(patient.id, start_at=START + timedelta(days=1))
    return patient, first, second, days, ProblemService(database.unit_of_work)


def load(database, patient):
    with database.unit_of_work() as unit:
        return unit.patients.get(patient.id)


@pytest.mark.parametrize("action", ["accept", "edit", "resolve"])
def test_review_undo_restores_forward_occurrences(database_manager, action):
    patient, _first, second, days, problems = make_case(database_manager)
    selected = second.problem_list.problems[0]
    third = days.create(patient.id, start_at=START + timedelta(days=2))
    later = third.problem_list.problems[0]
    problems.change_status(patient.id, third.id, later.id, ProblemStatus.IMPROVING)

    def snapshot():
        aggregate = load(database_manager, patient)
        return tuple(
            deepcopy(p)
            for day in aggregate.hospital_days if day.day_number >= second.day_number
            for p in day.problem_list.problems if p.lineage_id == selected.lineage_id
        )

    before = snapshot()
    if action == "accept":
        problems.set_relevance_reviewed(patient.id, second.id, selected.id, True)
    elif action == "edit":
        problems.update_from(
            patient.id, second.id, selected.id, title="Changed", description="New details",
            confirm_review=True,
        )
    else:
        problems.change_status_from(patient.id, second.id, selected.id, ProblemStatus.RESOLVED)
    after = snapshot()
    problems.undo_review(patient.id, second.id, before, after)
    restored = snapshot()
    for old, current in zip(before, restored, strict=True):
        assert current.title == old.title
        assert current.description == old.description
        assert current.status == old.status
        assert current.resolved_at == old.resolved_at
        assert current.relevance_reviewed_at == old.relevance_reviewed_at
    assert restored[1].status is ProblemStatus.IMPROVING
    original = load(database_manager, patient).hospital_days[0].problem_list.problems[0]
    assert original.title == "Anemia"


def test_review_undo_rejects_intervening_changes(database_manager):
    patient, _first, second, _days, problems = make_case(database_manager)
    selected = second.problem_list.problems[0]
    before = (deepcopy(selected),)
    accepted = problems.set_relevance_reviewed(patient.id, second.id, selected.id, True)
    after = (deepcopy(accepted),)
    problems.update_from(patient.id, second.id, selected.id, title="New clinical change")
    with pytest.raises(InvalidOperationError, match="changed after review"):
        problems.undo_review(patient.id, second.id, before, after)
    current = problems.list(patient.id, second.id)[0]
    assert current.title == "New clinical change"
    assert current.relevance_reviewed_at is not None


def test_review_undo_rolls_back_on_storage_failure(database_manager, monkeypatch):
    patient, _first, second, _days, problems = make_case(database_manager)
    selected = second.problem_list.problems[0]
    before = (deepcopy(selected),)
    accepted = problems.set_relevance_reviewed(patient.id, second.id, selected.id, True)
    after = (deepcopy(accepted),)
    original_save = SqlAlchemyPatientRepository.save

    def failing_save(repository, aggregate):
        original_save(repository, aggregate)
        raise TransactionError("Simulated storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(SqlAlchemyPatientRepository, "save", failing_save)
        with pytest.raises(ApplicationServiceError):
            problems.undo_review(patient.id, second.id, before, after)
    assert problems.list(patient.id, second.id)[0].relevance_reviewed_at is not None


def test_confirmations_are_day_specific_and_clinical_edits_retain_them(database_manager):
    patient, first, second, days, problems = make_case(database_manager)
    selected = second.problem_list.problems[0]
    third = days.create(patient.id, start_at=START + timedelta(days=2))
    problems.set_relevance_reviewed(patient.id, second.id, selected.id, True)
    database_manager.dispose()
    database_manager.initialize()
    restored = load(database_manager, patient)
    assert pending_review_count(restored, restored.hospital_days[0]) == 0
    assert pending_review_count(restored, restored.hospital_days[1]) == 1
    assert pending_review_count(restored, restored.hospital_days[2]) == 2
    problems.update_from(patient.id, second.id, selected.id, description="PCV stable")
    restored = load(database_manager, patient)
    assert restored.hospital_days[1].problem_list.problems[0].relevance_reviewed_at is not None
    assert restored.hospital_days[2].problem_list.problems[0].description == "PCV stable"
    assert restored.hospital_days[2].problem_list.problems[0].relevance_reviewed_at is None
    problems.set_relevance_reviewed(patient.id, second.id, selected.id, False)
    assert (
        pending_review_count(load(database_manager, patient), days.get(patient.id, second.id)) == 2
    )
    assert third.id != first.id


def test_edit_and_confirm_is_atomic_and_only_confirms_selected_day(database_manager, monkeypatch):
    patient, _first, second, days, problems = make_case(database_manager)
    days.create(patient.id, start_at=START + timedelta(days=2))
    selected = second.problem_list.problems[0]
    original_save = SqlAlchemyPatientRepository.save

    def failing_save(repository, aggregate):
        original_save(repository, aggregate)
        raise TransactionError("Simulated storage failure")

    with monkeypatch.context() as patch:
        patch.setattr(SqlAlchemyPatientRepository, "save", failing_save)
        with pytest.raises(ApplicationServiceError):
            problems.update_from(
                patient.id, second.id, selected.id, title="Edited", confirm_review=True
            )
    restored = load(database_manager, patient)
    for day in restored.hospital_days:
        assert day.problem_list.problems[0].title == "Anemia"
        assert day.problem_list.problems[0].relevance_reviewed_at is None
    problems.update_from(patient.id, second.id, selected.id, title="Edited", confirm_review=True)
    restored = load(database_manager, patient)
    assert restored.hospital_days[0].problem_list.problems[0].title == "Anemia"
    assert restored.hospital_days[1].problem_list.problems[0].relevance_reviewed_at is not None
    assert restored.hospital_days[2].problem_list.problems[0].title == "Edited"
    assert restored.hospital_days[2].problem_list.problems[0].relevance_reviewed_at is None


def test_resolution_reopening_and_new_problems(database_manager):
    patient, _first, second, days, problems = make_case(database_manager)
    selected = second.problem_list.problems[0]
    problems.add(patient.id, second.id, title="New concern")
    problems.change_status_from(patient.id, second.id, selected.id, ProblemStatus.RESOLVED)
    assert pending_review_count(load(database_manager, patient)) == 1
    problems.change_status_from(patient.id, second.id, selected.id, ProblemStatus.ACTIVE)
    assert pending_review_count(load(database_manager, patient)) == 2
    problems.set_relevance_reviewed(patient.id, second.id, selected.id, True)
    third = days.create(patient.id, start_at=START + timedelta(days=2))
    assert all(p.relevance_reviewed_at is None for p in third.problem_list.problems)
    assert pending_review_count(load(database_manager, patient)) == 3


def test_er_and_historical_days_are_excluded(database_manager):
    patient, _first, second, _days, problems = make_case(database_manager, CareMode.ER)
    assert pending_review_count(load(database_manager, patient)) == 0
    with pytest.raises(InvalidOperationError):
        problems.set_relevance_reviewed(
            patient.id, second.id, second.problem_list.problems[0].id, True
        )


def test_census_fast_and_search_paths_agree(database_manager):
    patient, _first, second, _days, problems = make_case(database_manager)
    search = SearchService(database_manager.unit_of_work)
    assert search.search()[0].pending_problem_reviews == 2
    assert search.search("Bella")[0].pending_problem_reviews == 2
    problems.set_relevance_reviewed(patient.id, second.id, second.problem_list.problems[0].id, True)
    assert search.search()[0].pending_problem_reviews == 1
    assert search.search("Bella")[0].pending_problem_reviews == 1


def test_snapshot_roundtrip_and_legacy_missing_fields(database_manager):
    patient, _first, second, _days, problems = make_case(database_manager)
    problems.set_relevance_reviewed(patient.id, second.id, second.problem_list.problems[0].id, True)
    patient = load(database_manager, patient)
    payload = encode_patient(patient)
    assert encode_patient(decode_patient(payload, patient.id)) == payload
    legacy = deepcopy(payload)
    for day in legacy["patient"]["fields"]["_hospital_days"]:
        del day["fields"]["problem_review_enabled"]
        for problem in day["fields"]["_problem_list"]["fields"]["_problems"]:
            del problem["fields"]["relevance_reviewed_at"]
    restored = decode_patient(legacy, patient.id)
    assert restored.hospital_days[0].problem_review_enabled is False
    assert restored.hospital_days[1].problem_review_enabled is True
    assert pending_review_count(restored) == 2


def test_upgrade_enables_only_latest_active_icu_day(database_manager):
    patient, _first, _second, _days, _problems = make_case(database_manager)
    er, _, _er_day, _, _ = make_case(database_manager, CareMode.ER)
    database_manager.dispose()
    manager = MigrationManager(database_manager.database_path)
    manager.downgrade("0017_care_modes")
    manager.upgrade()
    restored = load(database_manager, patient)
    assert restored.hospital_days[0].problem_review_enabled is False
    assert restored.hospital_days[1].problem_review_enabled is True
    assert pending_review_count(restored) == 2
    assert load(database_manager, er).hospital_days[-1].problem_review_enabled is False


def test_backup_and_restore_keep_partial_review(database_manager, tmp_path):
    patient, _first, second, _days, problems = make_case(database_manager)
    selected = second.problem_list.problems[0]
    problems.set_relevance_reviewed(patient.id, second.id, selected.id, True)
    backup = BackupManager(database_manager.database_path, tmp_path / "backups")
    snapshot = backup.create_backup()
    problems.set_relevance_reviewed(patient.id, second.id, selected.id, False)
    assert pending_review_count(load(database_manager, patient)) == 2
    backup.restore_backup(snapshot, prepare_for_replace=database_manager.dispose)
    database_manager.initialize()
    assert pending_review_count(load(database_manager, patient)) == 1


def test_sync_outbox_and_remote_apply_preserve_review(database_manager, tmp_path):
    from icu_patient_tracker.persistence.database import DatabaseManager
    from icu_patient_tracker.sync.contracts import ChangePage, ServerChange

    patient, _first, second, _days, problems = make_case(database_manager)
    selected = second.problem_list.problems[0]
    problems.set_relevance_reviewed(patient.id, second.id, selected.id, True)
    with database_manager.unit_of_work() as unit:
        operation = unit.clinical_sync.prepare()[0]
    remote = DatabaseManager(tmp_path / "remote.sqlite3")
    remote.initialize()
    try:
        with remote.unit_of_work() as unit:
            device = unit.sync.ensure_device("Remote")
            change = ServerChange(
                1, "patient_snapshot_v1", str(patient.id), "upsert", 1, operation.payload
            )
            assert unit.clinical_sync.apply_page(ChangePage((change,), 1, False), device.id)
        restored = load(remote, patient)
        assert pending_review_count(restored) == 1
        assert restored.hospital_days[-1].problem_list.problems[0].relevance_reviewed_at is not None
    finally:
        remote.dispose()
