"""Versioned, allowlisted patient snapshots; never deserialize executable objects."""

from __future__ import annotations

import json
from dataclasses import fields, is_dataclass
from datetime import date, datetime, time
from enum import Enum
from typing import Any
from uuid import UUID

from icu_patient_tracker.domain import enums
from icu_patient_tracker.domain.device import Device
from icu_patient_tracker.domain.diagnostic_result import DiagnosticResult
from icu_patient_tracker.domain.hospital_day import HospitalDay
from icu_patient_tracker.domain.instrumentation import Instrumentation
from icu_patient_tracker.domain.patient import Patient
from icu_patient_tracker.domain.problem import Problem
from icu_patient_tracker.domain.problem_list import ProblemList
from icu_patient_tracker.domain.reminder import Reminder
from icu_patient_tracker.domain.rounds import (
    RoundNote,
    RoundPass,
    RoundPatientReview,
    RoundPromotion,
)
from icu_patient_tracker.domain.soap_document import SOAPDocument
from icu_patient_tracker.domain.task import Task
from icu_patient_tracker.persistence.mapping import patient_from_record, patient_to_record

_CLASSES = {
    c.__name__: c
    for c in (
        Patient,
        HospitalDay,
        ProblemList,
        Problem,
        Instrumentation,
        Device,
        Task,
        Reminder,
        SOAPDocument,
        DiagnosticResult,
        RoundPatientReview,
        RoundPass,
        RoundNote,
        RoundPromotion,
    )
}
_ENUMS = {
    name: cls
    for name, cls in vars(enums).items()
    if isinstance(cls, type) and issubclass(cls, Enum) and cls is not Enum
}


def encode_patient(patient: Patient | None) -> dict[str, object]:
    return {"schema_version": 5, "patient": _encode(patient)}


def decode_patient(payload: dict[str, object], expected_id: UUID) -> Patient | None:
    if set(payload) != {"schema_version", "patient"} or type(payload["schema_version"]) is not int:
        raise ValueError("Unrecognized patient sync format.")
    # Format history: 1 original; 2 rounds; 3 care modes and per-document EMR state;
    # 4 (released v0.1.5) is the v1 layout with optional device placement dates;
    # 5 is the v3 layout with optional device placement dates.
    if payload["schema_version"] not in {1, 2, 3, 4, 5}:
        raise ValueError(
            "This patient sync format requires a newer app. "
            "Update ICU Patient Tracker on both Mac and Windows before syncing."
        )
    if payload["schema_version"] == 4:
        payload = {**payload, "schema_version": 1}
    if payload["schema_version"] == 1:
        payload = _upgrade_v1(payload)
    if payload["schema_version"] == 2:
        payload = _upgrade_v2(payload)
    raw_patient = payload["patient"]
    result = _decode(raw_patient)
    if (
        isinstance(result, Patient)
        and result.hospital_days
        and result.care_mode is enums.CareMode.ICU
        and result.admission_status is enums.AdmissionStatus.ADMITTED
    ):
        # Decode has already validated the structure before inspecting legacy fields.
        assert isinstance(raw_patient, dict)
        legacy_ids = {
            d["fields"]["id"]["value"]
            for d in raw_patient["fields"]["_hospital_days"]
            if "problem_review_enabled" not in d["fields"]
        }
        latest = result.hospital_days[-1]
        if str(latest.id) in legacy_ids:
            latest.problem_review_enabled = True
    if result is None:
        return None
    if not isinstance(result, Patient) or result.id != expected_id:
        raise ValueError("Patient identity does not match its sync record.")
    # Reuse canonical persistence relationship validation and domain constructors.
    validated = patient_from_record(patient_to_record(result))
    if encode_patient(validated) != encode_patient(result):
        raise ValueError("Patient snapshot contains inconsistent relationships or ordering.")
    return validated


def _upgrade_v1(payload: dict[str, object]) -> dict[str, object]:
    """Add the empty rounds collection omitted by pre-rounds patient snapshots."""
    upgraded: dict[str, object] = json.loads(json.dumps(payload))
    patient = upgraded.get("patient")
    if isinstance(patient, dict):
        raw = patient.get("fields")
        if isinstance(raw, dict):
            raw["_round_reviews"] = []
    upgraded["schema_version"] = 2
    return upgraded


def _upgrade_v2(payload: dict[str, object]) -> dict[str, object]:
    """Default legacy patients to ICU and migrate day-level SOAP handoff state."""
    upgraded: dict[str, object] = json.loads(json.dumps(payload))
    patient = upgraded.get("patient")
    if isinstance(patient, dict):
        raw = patient.get("fields")
        if isinstance(raw, dict):
            raw["care_mode"] = {"type": "CareMode", "value": "icu"}
            days = raw.get("_hospital_days")
            if isinstance(days, list):
                for day in days:
                    if not isinstance(day, dict):
                        continue
                    day_fields = day.get("fields")
                    if not isinstance(day_fields, dict):
                        continue
                    day_uploaded = day_fields.get("emr_uploaded") is True
                    documents = day_fields.get("_soap_documents")
                    if not isinstance(documents, list):
                        continue
                    for document in documents:
                        if not isinstance(document, dict):
                            continue
                        document_fields = document.get("fields")
                        if not isinstance(document_fields, dict):
                            continue
                        kind = document_fields.get("document_type")
                        is_daily = (
                            isinstance(kind, dict)
                            and kind.get("type") == "SOAPDocumentType"
                            and kind.get("value") == "daily"
                        )
                        document_fields["emr_uploaded"] = bool(day_uploaded and is_daily)
    upgraded["schema_version"] = 3
    return upgraded


def encode_value(value: Any) -> Any:
    """Encode one domain value with the same rules as full patient snapshots."""
    return _encode(value)


def dump_payload(payload: dict[str, object]) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _encode(value: Any) -> Any:
    if isinstance(value, Enum):
        return {"type": type(value).__name__, "value": value.value}
    if isinstance(value, (UUID, datetime, date, time)):
        return {"type": type(value).__name__, "value": str(value)}
    if is_dataclass(value) and not isinstance(value, type):
        return {
            "type": type(value).__name__,
            "fields": {field.name: _encode(getattr(value, field.name)) for field in fields(value)},
        }
    if isinstance(value, tuple):
        return {"type": "tuple", "value": [_encode(item) for item in value]}
    if isinstance(value, list):
        return [_encode(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise ValueError("Unsupported patient snapshot field.")


def _decode(value: Any, depth: int = 0) -> Any:
    if depth > 30:
        raise ValueError("Patient snapshot is too deeply nested.")
    if isinstance(value, list):
        return [_decode(item, depth + 1) for item in value]
    if not isinstance(value, dict):
        return value
    kind = value.get("type")
    if kind in _CLASSES:
        cls = _CLASSES[kind]
        raw = value.get("fields")
        if isinstance(raw, dict):
            raw = dict(raw)
            if kind == "Problem":
                raw.setdefault("relevance_reviewed_at", None)
            elif kind == "HospitalDay":
                raw.setdefault("problem_review_enabled", False)
        if not isinstance(raw, dict) or set(raw) != {field.name for field in fields(cls)}:
            raise ValueError("Unknown or missing patient snapshot fields.")
        decoded = {key: _decode(item, depth + 1) for key, item in raw.items()}
        instance = cls(**{field.name: decoded[field.name] for field in fields(cls) if field.init})
        for field in fields(cls):
            if not field.init:
                setattr(instance, field.name, decoded[field.name])
        if "updated_at" in decoded:
            # Only some snapshot classes carry an updated_at timestamp.
            setattr(instance, "updated_at", decoded["updated_at"])  # noqa: B010
        return instance
    if set(value) != {"type", "value"}:
        raise ValueError("Invalid snapshot field.")
    if kind in _ENUMS:
        return _ENUMS[kind](value["value"])
    if kind == "UUID":
        return UUID(value["value"])
    if kind == "datetime":
        return datetime.fromisoformat(value["value"])
    if kind == "date":
        return date.fromisoformat(value["value"])
    if kind == "time":
        return time.fromisoformat(value["value"])
    if kind == "tuple":
        return tuple(_decode(item, depth + 1) for item in value["value"])
    raise ValueError("Unknown snapshot type.")
