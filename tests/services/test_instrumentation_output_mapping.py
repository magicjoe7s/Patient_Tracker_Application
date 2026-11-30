"""Recognition of free-text instrumentation that contributes to Ins/Out."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from icu_patient_tracker.domain.device import Device
from icu_patient_tracker.domain.enums import DeviceType
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.services.instrumentation_service import (
    device_line,
    device_output_label,
    reconcile_instrumentation_lines,
)


def free_text_device(line: str) -> Device:
    return Device(uuid4(), uuid4(), DeviceType.OTHER, line, datetime.now(UTC))


@pytest.mark.parametrize(
    ("line", "expected"),
    (
        ("U-cath — placed today", "UOP"),
        ("u cath", "UOP"),
        ("Foley catheter", "UOP"),
        ("Urinary catheter", "UOP"),
        ("Left chest tube", "Left chest tube output"),
        ("Right thoracostomy tube #2", "Right chest tube #2 output"),
        ("Right abdominal JP drain", "Right abdominal drain output"),
        ("SQ drain — left", "Left subcutaneous drain output"),
    ),
)
def test_free_text_output_device_aliases(line: str, expected: str) -> None:
    assert device_output_label(free_text_device(line)) == expected


def test_unrelated_instrumentation_does_not_add_output() -> None:
    assert device_output_label(free_text_device("PIV — left cephalic")) is None


def test_free_text_does_not_invent_placement_time() -> None:
    start = datetime(2026, 10, 19, 8, tzinfo=UTC)
    day = HospitalDay(uuid4(), start.date(), 1, start)
    reconcile_instrumentation_lines(day, ("Peripheral catheter, details unknown",))
    device = day.instrumentation.active_devices[0]
    assert device.placed_at is None
    assert device.created_at is not None


@pytest.mark.parametrize(
    ("device_type", "location", "size", "expected"),
    (
        (DeviceType.URINARY_CATHETER, "internal", "8 Fr", "U-cath: size 8 Fr | placed 07-20"),
        (
            DeviceType.FECAL_FOLEY,
            "internal",
            None,
            "Fecal foley: placed 07-20",
        ),
        (
            DeviceType.ABDOMINAL_DRAIN,
            "Right abdomen",
            "15 Fr",
            "Drain: Right abdomen | placed 07-20",
        ),
        (DeviceType.LONG_LINE, "Left", "20 ga", "Long line: Left | size 20 ga | placed 07-20"),
        (
            DeviceType.NASOGASTRIC_TUBE,
            "Left nare",
            "8 Fr",
            "NG tube: Left nare | size 8 Fr | placed 07-20",
        ),
        (
            DeviceType.ESOPHAGOSTOMY_TUBE,
            "Left neck",
            "14 Fr",
            "Esophagostomy tube: Left neck | size 14 Fr | placed 07-20",
        ),
    ),
)
def test_structured_device_lines_apply_instrument_specific_fields(
    device_type: DeviceType, location: str, size: str | None, expected: str
) -> None:
    device = Device(
        uuid4(),
        uuid4(),
        device_type,
        location,
        datetime(2026, 7, 20, 8, tzinfo=UTC),
        size=size,
    )

    assert device_line(device) == expected
