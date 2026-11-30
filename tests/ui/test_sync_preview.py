"""Conflict previews identify changed clinical fields and their edit timing."""

from icu_patient_tracker.ui.sync_preview import compare_snapshots, recommended_source


def _snapshot(name: str, updated_at: str = "2026-10-03T12:00:00+00:00") -> dict[str, object]:
    return {
        "patient": {
            "fields": {
                "name": name,
                "species": "Canine",
                "id": {"type": "UUID", "value": "ignored"},
                "updated_at": {"type": "datetime", "value": updated_at},
            }
        }
    }


def test_compare_snapshots_shows_only_local_and_server_differences() -> None:
    comparison = compare_snapshots(_snapshot("Bella"), _snapshot("Belle"))

    assert "PATIENT: Bella / Belle" in comparison
    assert "Location: Patient record" in comparison
    assert "Field: Name" in comparison
    assert "This computer: Bella" in comparison
    assert "Other computer / server: Belle" in comparison
    assert "Species" not in comparison


def test_compare_snapshots_suggests_the_version_with_the_latest_edit() -> None:
    local = _snapshot("Bella", "2026-10-03T13:00:00+00:00")
    server = _snapshot("Belle", "2026-10-03T12:00:00+00:00")

    comparison = compare_snapshots(local, server)

    assert recommended_source(local, server) == "local"
    assert "SUGGESTED COMPLETE VERSION: Keep this computer" in comparison
    assert "Suggested for this discrepancy: This computer" in comparison


def test_nested_discrepancy_includes_its_location() -> None:
    local = _snapshot("Bella")
    server = _snapshot("Bella")
    local["patient"]["fields"]["_hospital_days"] = [
        {
            "type": "HospitalDay",
            "fields": {
                "id": {"type": "UUID", "value": "day-id"},
                "day_number": 2,
                "assessment": "Improving",
            },
        }
    ]
    server["patient"]["fields"]["_hospital_days"] = [
        {
            "type": "HospitalDay",
            "fields": {
                "id": {"type": "UUID", "value": "day-id"},
                "day_number": 2,
                "assessment": "Stable",
            },
        }
    ]

    comparison = compare_snapshots(local, server)

    assert "Location: Patient record > Hospital days > Hospital day 2" in comparison
    assert "Field: Assessment" in comparison
