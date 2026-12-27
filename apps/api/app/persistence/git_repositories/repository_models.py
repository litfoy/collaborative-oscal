# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    LargeBinary,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.base import Base


class TechnicalSourceRecord(Base):
    __tablename__ = "technical_repository_sources"
    __table_args__ = (
        UniqueConstraint("tenant_id", "locator", name="uq_technical_repository_locator"),
        ForeignKeyConstraint(
            ["tenant_id", "id", "snapshot_id"],
            ["technical_repository_snapshots.tenant_id", "technical_repository_snapshots.source_id",
             "technical_repository_snapshots.id"],
            name="fk_technical_repository_visible_snapshot", use_alter=True, ondelete="RESTRICT",
        ),
        CheckConstraint("version >= 1 AND generation >= 0", name="ck_technical_repository_tokens"),
        CheckConstraint(
            "(generation = 0) = (snapshot_id IS NULL) AND "
            "(snapshot_id IS NULL) = (activated_at IS NULL)",
            name="ck_technical_repository_binding",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), primary_key=True,
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    locator: Mapped[str] = mapped_column(String(512))
    name: Mapped[str] = mapped_column(String(160))
    ref: Mapped[str] = mapped_column(String(192))
    roots: Mapped[list[str]] = mapped_column(JSONB)
    active: Mapped[bool]
    version: Mapped[int]
    generation: Mapped[int]
    snapshot_id: Mapped[UUID | None]
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class TechnicalSnapshotRecord(Base):
    __tablename__ = "technical_repository_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "source_id"],
            ["technical_repository_sources.tenant_id", "technical_repository_sources.id"],
            name="fk_technical_snapshot_source", ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id", "source_id", "commit", "roots_sha256", name="uq_technical_pin",
        ),
        CheckConstraint(
            "total_bytes >= 0 AND catalog_count >= 0", name="ck_technical_snapshot_size"
        ),
        CheckConstraint("content_storage IN ('legacy', 'git')",
                        name="ck_technical_snapshot_storage"),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    source_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    commit: Mapped[str] = mapped_column(String(64))
    object_format: Mapped[str] = mapped_column(String(8))
    content_storage: Mapped[str] = mapped_column(String(8), server_default="legacy")
    ref: Mapped[str] = mapped_column(String(192))
    roots: Mapped[list[str]] = mapped_column(JSONB)
    roots_sha256: Mapped[str] = mapped_column(String(64))
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    policy_version: Mapped[str] = mapped_column(String(64))
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    acquired_by: Mapped[UUID] = mapped_column(ForeignKey("user_identities.id", ondelete="RESTRICT"))
    catalog_count: Mapped[int]
    total_bytes: Mapped[int]


class TechnicalCatalogRecord(Base):
    __tablename__ = "technical_repository_catalogs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "source_id", "snapshot_id"],
            ["technical_repository_snapshots.tenant_id", "technical_repository_snapshots.source_id",
             "technical_repository_snapshots.id"],
            name="fk_technical_catalog_snapshot", ondelete="RESTRICT",
        ),
        CheckConstraint(
            "byte_length > 0 AND ((storage_kind = 'legacy' AND content IS NOT NULL "
            "AND byte_length = octet_length(content)) OR "
            "(storage_kind = 'git' AND content IS NULL))",
            name="ck_technical_catalog_size",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    source_id: Mapped[UUID] = mapped_column(primary_key=True)
    snapshot_id: Mapped[UUID] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(String(512), primary_key=True)
    byte_length: Mapped[int]
    raw_sha256: Mapped[str] = mapped_column(String(64))
    storage_kind: Mapped[str] = mapped_column(String(8), server_default="legacy")
    content: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    # This projection is not queried by key. JSON preserves source strings such as \u0000,
    # which PostgreSQL JSONB cannot represent. Original document authority remains the bytes.
    occurrence: Mapped[dict[str, Any]] = mapped_column(JSON)







