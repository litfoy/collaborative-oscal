# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ColumnElement, Select, String, func, select, type_coerce
from sqlalchemy.orm import Session

from app.application.repository_contracts import CatalogOccurrence, RepositoryError
from app.domain.git_repositories.repository_revision import manifest_digest
from app.persistence.git_repositories.repository_models import (
    TechnicalCatalogRecord,
    TechnicalSnapshotRecord,
    TechnicalSourceRecord,
)

ROW_OVERHEAD = 1024


def unavailable() -> RepositoryError:
    return RepositoryError(
        409, "REPOSITORY_INPUTS_UNAVAILABLE", "The validated inputs are unavailable.",
    )


class TechnicalRepositoryStore:
    def __init__(self, session: Session, tenant_id: UUID) -> None:
        self.session = session
        self.tenant_id = tenant_id

    def sources(self) -> list[TechnicalSourceRecord]:
        return list(self.session.scalars(select(TechnicalSourceRecord).where(
            TechnicalSourceRecord.tenant_id == self.tenant_id,
        ).order_by(TechnicalSourceRecord.name, TechnicalSourceRecord.id)))

    def source(self, source_id: UUID) -> TechnicalSourceRecord | None:
        return self.session.get(TechnicalSourceRecord, (self.tenant_id, source_id))

    def snapshot(self, source: TechnicalSourceRecord) -> TechnicalSnapshotRecord | None:
        if source.snapshot_id is None:
            return None
        result = self.session.get(
            TechnicalSnapshotRecord, (self.tenant_id, source.id, source.snapshot_id)
        )
        if result is None:
            raise unavailable()
        return result

    def find_pin(
        self, source_id: UUID, commit: str, roots_sha256: str,
    ) -> TechnicalSnapshotRecord | None:
        return self.session.scalar(select(TechnicalSnapshotRecord).where(
            TechnicalSnapshotRecord.tenant_id == self.tenant_id,
            TechnicalSnapshotRecord.source_id == source_id,
            TechnicalSnapshotRecord.commit == commit,
            TechnicalSnapshotRecord.roots_sha256 == roots_sha256,
        ))

    def _catalog_scope(
        self, snapshot: TechnicalSnapshotRecord,
    ) -> tuple[ColumnElement[bool], ...]:
        return (
            TechnicalCatalogRecord.tenant_id == self.tenant_id,
            TechnicalCatalogRecord.source_id == snapshot.source_id,
            TechnicalCatalogRecord.snapshot_id == snapshot.id,
        )

    def catalog_query(
        self, snapshot: TechnicalSnapshotRecord,
    ) -> Select[TechnicalCatalogRecord]:
        return select(TechnicalCatalogRecord).where(*self._catalog_scope(snapshot))

    def inventory(
        self, source: TechnicalSourceRecord, snapshot: TechnicalSnapshotRecord
    ) -> tuple[CatalogOccurrence, ...]:
        # Hash in PostgreSQL without loading every original into the API process on status/list.
        digest = type_coerce(
            func.encode(func.sha256(TechnicalCatalogRecord.content), "hex"), String,
        )
        statement = select(TechnicalCatalogRecord, digest).where(
            *self._catalog_scope(snapshot),
        ).order_by(TechnicalCatalogRecord.path)
        rows = self.session.execute(statement)
        entries = []
        occurrences = []
        for row in rows:
            record, actual_digest = row[0], row[1]
            try:
                occurrence = CatalogOccurrence.model_validate(record.occurrence)
            except ValidationError:
                raise unavailable() from None
            if (occurrence.path, occurrence.byte_length, occurrence.raw_sha256) != (
                record.path, record.byte_length, record.raw_sha256
            ) or (record.storage_kind == "legacy" and actual_digest != record.raw_sha256) or (
                record.storage_kind != snapshot.content_storage
            ):
                raise unavailable()
            entries.append((record.path, record.byte_length, record.raw_sha256))
            occurrences.append(occurrence)
        if (
            len(entries) != snapshot.catalog_count
            or sum(entry[1] for entry in entries) != snapshot.total_bytes
            or manifest_digest(source.locator, snapshot.commit, snapshot.object_format,
                               tuple(snapshot.roots), entries) != snapshot.manifest_sha256
        ):
            raise unavailable()
        return tuple(occurrences)

    def retained_usage(self) -> int:
        # A nonzero floor bounds metadata growth even for empty trees and tiny Catalogs.
        result = self.session.scalar(select(func.coalesce(func.sum(
            TechnicalSnapshotRecord.total_bytes
            + ROW_OVERHEAD * (TechnicalSnapshotRecord.catalog_count + 1)
        ), 0)).where(TechnicalSnapshotRecord.tenant_id == self.tenant_id))
        return int(result or 0)










