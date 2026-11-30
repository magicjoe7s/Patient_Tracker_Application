"""Persistent guided-rounds records owned by a patient aggregate."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from uuid import UUID, uuid4

from icu_patient_tracker.domain.enums import (
    RoundNoteStatus,
    RoundPromotionType,
    RoundShiftType,
)
from icu_patient_tracker.domain.validation import require_aware_datetime, require_enum, require_text


@dataclass(slots=True)
class RoundPromotion:
    destination: RoundPromotionType
    target_id: UUID | None = None
    promoted_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    published_at: datetime | None = None
    id: UUID = field(default_factory=uuid4)

    def __post_init__(self) -> None:
        self.destination = require_enum(self.destination, RoundPromotionType, "destination")
        require_aware_datetime(self.promoted_at, "promoted_at")
        if self.published_at is not None:
            require_aware_datetime(self.published_at, "published_at")


@dataclass(slots=True)
class RoundNote:
    text: str
    occurred_at: datetime
    status: RoundNoteStatus = RoundNoteStatus.ACTIVE
    id: UUID = field(default_factory=uuid4)
    promotions: list[RoundPromotion] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.text = require_text(self.text, "text")
        require_aware_datetime(self.occurred_at, "occurred_at")
        self.status = require_enum(self.status, RoundNoteStatus, "status")

    def promote(
        self, destination: RoundPromotionType, target_id: UUID | None = None
    ) -> RoundPromotion:
        if any(
            item.destination is destination and item.target_id == target_id
            for item in self.promotions
        ):
            raise ValueError("This note has already been promoted to that destination.")
        promotion = RoundPromotion(destination, target_id)
        self.promotions.append(promotion)
        return promotion


@dataclass(slots=True)
class RoundPass:
    reviewed_at: datetime
    confirmations: tuple[str, ...]
    review_update: str = ""
    warnings_acknowledged: bool = False
    next_check_at: datetime | None = None
    recheck_task_id: UUID | None = None
    published_at: datetime | None = None
    id: UUID = field(default_factory=uuid4)

    def __post_init__(self) -> None:
        require_aware_datetime(self.reviewed_at, "reviewed_at")
        if self.next_check_at is not None:
            require_aware_datetime(self.next_check_at, "next_check_at")
        if self.published_at is not None:
            require_aware_datetime(self.published_at, "published_at")
        self.confirmations = tuple(dict.fromkeys(self.confirmations))
        self.review_update = self.review_update.strip()


@dataclass(slots=True)
class RoundPatientReview:
    patient_id: UUID
    shift_id: UUID
    shift_type: RoundShiftType
    started_at: datetime
    position: int
    hospital_day_id: UUID | None = None
    segment: int = 1
    ended_at: datetime | None = None
    id: UUID = field(default_factory=uuid4)
    passes: list[RoundPass] = field(default_factory=list)
    notes: list[RoundNote] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.shift_type = require_enum(self.shift_type, RoundShiftType, "shift_type")
        require_aware_datetime(self.started_at, "started_at")
        if self.ended_at is not None:
            require_aware_datetime(self.ended_at, "ended_at")
        if self.position < 0 or self.segment < 1:
            raise ValueError("Round position and segment are invalid.")

    @property
    def latest_pass(self) -> RoundPass | None:
        return max(self.passes, key=lambda item: item.reviewed_at, default=None)
