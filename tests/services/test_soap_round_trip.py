"""Round-trip guarantees for two-way SOAP sync, checked over many random charts.

For every generated chart:

1. Rendering the chart into a note and parsing it back yields the chart's values.
2. Saving a note the clinician has not touched changes nothing in the chart and
   produces no sync receipt (the sync never "invents" edits).
3. Re-rendering every synced section of a fresh note is a no-op.
"""

from __future__ import annotations

import random
from pathlib import Path

import pytest

from icu_patient_tracker.domain.enums import Acuity, CareMode, CodeStatus, SOAPDocumentType
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.persistence.database import DatabaseManager
from icu_patient_tracker.services.er_document_mapping import ERDocumentMapper
from icu_patient_tracker.services.hospital_day_service import HospitalDayService
from icu_patient_tracker.services.instrumentation_service import (
    InstrumentationService,
    device_line,
)
from icu_patient_tracker.services.patient_service import PatientService
from icu_patient_tracker.services.problem_service import ProblemService
from icu_patient_tracker.services.soap_mapping import CanonicalSOAPMapper
from icu_patient_tracker.services.soap_service import SOAPService
from icu_patient_tracker.services.soap_sync import structural_fingerprint

PROBLEM_WORDS = (
    "AKI", "Aspiration pneumonia", "Hypoglycemia", "Sepsis", "IMHA", "Pancreatitis",
    "Hypokalemia", "Seizures", "GDV", "Pleural effusion", "DKA", "Anemia",
)
DETAIL_WORDS = ("r/o leptospirosis", "monitor PCV q12h", "lactate 3.1", "NPO", "on fluids")
DEVICE_LINES = (
    "Arterial line - left dorsal pedal", "Oxygen hood at 40%", "Feeding tube", "Drain - abdomen",
)
TEXT_WORDS = ("BAR", "QAR", "mild tachycardia", "CRT <2s", "pulses strong", "lungs clear")
SEEDS = range(20)


def _text(rng: random.Random) -> str:
    return "\n".join(
        ", ".join(rng.sample(TEXT_WORDS, rng.randint(1, 3))) for _ in range(rng.randint(1, 3))
    )


class Chart:
    def __init__(self, database: DatabaseManager, rng: random.Random, care_mode: CareMode):
        factory = database.unit_of_work
        self.factory = factory
        self.patients = PatientService(factory)
        self.days = HospitalDayService(factory)
        self.problems = ProblemService(factory)
        self.devices = InstrumentationService(factory)
        self.soap = SOAPService(factory)
        patient = self.patients.create(name="Round Trip", species="Canine", care_mode=care_mode)
        self.patient_id = patient.id
        self.day_id = self.patients.get(patient.id).hospital_days[-1].id
        for title in rng.sample(PROBLEM_WORDS, rng.randint(0, 6)):
            details = "\n".join(rng.sample(DETAIL_WORDS, rng.randint(0, 2)))
            self.problems.add(self.patient_id, self.day_id, title=title, description=details)
        lines = tuple(rng.sample(DEVICE_LINES, rng.randint(0, 3)))
        if lines:
            self.devices.replace_active_lines(self.patient_id, self.day_id, lines)
        self.days.update(
            self.patient_id,
            self.day_id,
            acuity=rng.choice([a for a in Acuity if a is not Acuity.UNKNOWN]),
            physical_examination=_text(rng),
            treatment_changes=_text(rng),
            assessment=_text(rng),
        )
        self.patients.update_summary(
            self.patient_id,
            code_status=rng.choice([CodeStatus.FULL_CODE, CodeStatus.DO_NOT_RESUSCITATE]),
        )

    def fingerprint(self) -> str:
        with self.factory() as unit_of_work:
            return structural_fingerprint(unit_of_work.patients.get(self.patient_id), self.day_id)

    def day(self) -> HospitalDay:
        return self.days.get(self.patient_id, self.day_id)


@pytest.fixture
def database(tmp_path: Path):
    manager = DatabaseManager(tmp_path / "round_trip.sqlite3")
    manager.initialize()
    yield manager
    manager.dispose()


@pytest.mark.parametrize("seed", SEEDS)
def test_icu_soap_round_trip(database: DatabaseManager, seed: int) -> None:
    chart = Chart(database, random.Random(seed), CareMode.ICU)
    document = chart.soap.create(chart.patient_id, chart.day_id, author="Clinician")
    day = chart.day()

    parsed = CanonicalSOAPMapper().parse(document.markdown_text)
    active = day.problem_list.active_problems
    # An empty problem list renders as a placeholder, which reads back as "no section".
    titles = [entry.splitlines()[0] for entry in parsed.problems or ()]
    assert titles == [p.title for p in active]
    device_lines = [device_line(device) for device in day.instrumentation.active_devices]
    assert list(parsed.instrumentation or ()) == device_lines
    assert parsed.physical_examination == day.physical_examination
    assert parsed.treatment_changes == day.treatment_changes
    assert parsed.assessment == day.assessment

    before = chart.fingerprint()
    chart.soap.save_markdown(chart.patient_id, chart.day_id, document.id, document.markdown_text)
    assert chart.fingerprint() == before
    assert chart.soap.last_sync_receipt() is None
    after_day = chart.day()
    assert after_day.physical_examination == day.physical_examination
    assert after_day.treatment_changes == day.treatment_changes
    assert after_day.assessment == day.assessment

    refreshed = chart.soap.refresh_markdown(
        chart.patient_id,
        chart.day_id,
        document.id,
        sections=(
            "problem_list", "instrumentation", "physical_examination",
            "treatment_changes", "assessment", "meta",
        ),
    )
    assert refreshed.markdown_text == document.markdown_text


@pytest.mark.parametrize("seed", SEEDS)
@pytest.mark.parametrize(
    ("care_mode", "document_type"),
    [(CareMode.ER, SOAPDocumentType.ADMISSION), (CareMode.HOSPITALIST, SOAPDocumentType.PROGRESS)],
)
def test_er_note_round_trip(
    database: DatabaseManager, seed: int, care_mode: CareMode, document_type: SOAPDocumentType
) -> None:
    chart = Chart(database, random.Random(seed), care_mode)
    document = chart.soap.create(
        chart.patient_id, chart.day_id, author="Clinician", document_type=document_type
    )
    parsed = ERDocumentMapper().parse(document_type, document.markdown_text)
    active = chart.day().problem_list.active_problems
    assert [entry.title for entry in parsed.problems or ()] == [p.title for p in active]

    before = chart.fingerprint()
    chart.soap.save_markdown(chart.patient_id, chart.day_id, document.id, document.markdown_text)
    assert chart.fingerprint() == before
    assert chart.soap.last_sync_receipt() is None
