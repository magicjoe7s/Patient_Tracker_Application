"""SQLAlchemy persistence for immutable scribe-rounds imports."""

from __future__ import annotations

import json
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from icu_patient_tracker.domain.scribe_rounds import (
    ScribeRoundsEntry,
    ScribeRoundsImport,
)
from icu_patient_tracker.persistence.exceptions import TransactionError
from icu_patient_tracker.persistence.orm_models import (
    ScribeRoundsEntryRecord,
    ScribeRoundsImportRecord,
)


class SqlAlchemyScribeRoundsRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def add(self, imported: ScribeRoundsImport) -> None:
        record = ScribeRoundsImportRecord(
            id=imported.id,
            source_hash=imported.source_hash,
            source_title=imported.source_title,
            source_text=imported.source_text,
            rounds_date=imported.rounds_date,
            shift_type=imported.shift_type,
            shift_id=imported.shift_id,
            imported_at=imported.imported_at,
            entries=[
                ScribeRoundsEntryRecord(
                    id=entry.id,
                    source_order=entry.source_order,
                    service_name=entry.service,
                    source_patient_name=entry.source_patient_name,
                    matched_patient_id=entry.matched_patient_id,
                    hospital_day_id=entry.hospital_day_id,
                    markdown_text=entry.markdown_text,
                    plan_json=json.dumps(entry.plan_items),
                    task_ids_json=json.dumps([str(item) for item in entry.task_ids]),
                    applied_at=entry.applied_at,
                )
                for entry in imported.entries
            ],
        )
        self._session.add(record)

    def hash_exists(self, source_hash: str) -> bool:
        try:
            return (
                self._session.scalar(
                    select(ScribeRoundsImportRecord.id).where(
                        ScribeRoundsImportRecord.source_hash == source_hash
                    )
                )
                is not None
            )
        except SQLAlchemyError as error:
            raise TransactionError("Scribe import identity could not be checked.") from error

    def list_for_patient(self, patient_id: UUID) -> tuple[ScribeRoundsImport, ...]:
        try:
            records = self._session.scalars(
                select(ScribeRoundsImportRecord)
                .join(ScribeRoundsEntryRecord)
                .where(ScribeRoundsEntryRecord.matched_patient_id == patient_id)
                .options(selectinload(ScribeRoundsImportRecord.entries))
                .order_by(ScribeRoundsImportRecord.imported_at.desc())
            ).unique()
        except SQLAlchemyError as error:
            raise TransactionError("Scribe rounds could not be loaded.") from error
        return tuple(self._from_record(record) for record in records)

    @staticmethod
    def _from_record(record: ScribeRoundsImportRecord) -> ScribeRoundsImport:
        return ScribeRoundsImport(
            id=record.id,
            source_hash=record.source_hash,
            source_title=record.source_title,
            source_text=record.source_text,
            rounds_date=record.rounds_date,
            shift_type=record.shift_type,
            shift_id=record.shift_id,
            imported_at=record.imported_at,
            entries=tuple(
                ScribeRoundsEntry(
                    id=entry.id,
                    import_id=record.id,
                    source_order=entry.source_order,
                    service=entry.service_name,
                    source_patient_name=entry.source_patient_name,
                    matched_patient_id=entry.matched_patient_id,
                    hospital_day_id=entry.hospital_day_id,
                    markdown_text=entry.markdown_text,
                    plan_items=tuple(json.loads(entry.plan_json)),
                    task_ids=tuple(UUID(item) for item in json.loads(entry.task_ids_json)),
                    applied_at=entry.applied_at,
                )
                for entry in sorted(record.entries, key=lambda item: item.source_order)
            ),
        )
