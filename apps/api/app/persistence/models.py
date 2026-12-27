# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    FetchedValue,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.persistence.base import Base as Base
from app.persistence.git_repositories import repository_models as repository_models


class TenantRecord(Base):
    __tablename__ = "tenants"
    __table_args__ = (UniqueConstraint("slug", name="uq_tenants_slug"),)

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DemoSeedRunRecord(Base):
    __tablename__ = "demo_seed_runs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_demo_seed_runs_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        Index("ix_demo_seed_runs_tenant_applied", "tenant_id", "applied_at"),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    seed_name: Mapped[str] = mapped_column(String(100), primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class UserIdentityRecord(Base):
    __tablename__ = "user_identities"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_user_identities_issuer_subject"),
        CheckConstraint(
            "actor_kind IN ('human', 'technical')", name="ck_user_identities_actor_kind"
        ),
        CheckConstraint(
            "identity_assurance IN ('unattested', 'distinct', 'ambiguous')",
            name="ck_user_identities_identity_assurance",
        ),
        CheckConstraint(
            "CASE WHEN actor_kind = 'technical' "
            "THEN issuer = 'urn:collaborative-oscal:technical' "
            "ELSE lower(issuer) <> 'urn:collaborative-oscal:technical' END",
            name="ck_user_identities_reserved_technical_issuer",
        ),
        CheckConstraint(
            "actor_kind = 'human' OR identity_assurance = 'unattested'",
            name="ck_user_identities_technical_assurance",
        ),
        # Parent key of fk_participation_events_actor (29.1c4a): event actor kind = identity kind.
        UniqueConstraint("id", "actor_kind", name="uq_user_identities_id_actor_kind"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    issuer: Mapped[str] = mapped_column(String(2048), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    email: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Database defaults only (ADR 0029 §2): the runtime role cannot insert or change them.
    actor_kind: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'human'")
    )
    identity_assurance: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=text("'unattested'")
    )


class TenantMembershipRecord(Base):
    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", name="uq_tenant_memberships_tenant_user"),
        CheckConstraint(
            "role IN ('tenant_admin', 'catalog_editor', 'viewer')",
            name="ck_tenant_memberships_role",
        ),
        CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_tenant_memberships_status",
        ),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_tenant_memberships_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["user_id"],
            ["user_identities.id"],
            name="fk_tenant_memberships_user_id_user_identities",
            ondelete="CASCADE",
        ),
        Index("ix_tenant_memberships_user", "user_id"),
        Index("ix_tenant_memberships_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    user_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OrganizationRecord(Base):
    __tablename__ = "organizations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_organizations_tenant_id"),
        UniqueConstraint("tenant_id", "slug", name="uq_organizations_tenant_slug"),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_organizations_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_organizations_parent_same_tenant",
            ondelete="RESTRICT",
        ),
        Index("ix_organizations_tenant_parent", "tenant_id", "parent_organization_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    parent_organization_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CatalogRecord(Base):
    __tablename__ = "catalogs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_catalogs_tenant_id"),
        CheckConstraint(
            "origin_type IN ('imported', 'custom')",
            name="ck_catalogs_origin_type",
        ),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_catalogs_tenant_id_tenants",
            ondelete="RESTRICT",
        ),
        Index("ix_catalogs_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    origin_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_uri: Mapped[str | None] = mapped_column(Text)
    source_organization: Mapped[str | None] = mapped_column(String(255))
    license_identifier: Mapped[str | None] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class CatalogRevisionRecord(Base):
    __tablename__ = "catalog_revisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_catalog_revisions_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "catalog_id",
            "revision_number",
            name="uq_catalog_revisions_tenant_catalog_number",
        ),
        UniqueConstraint(
            "tenant_id",
            "catalog_id",
            "id",
            name="uq_catalog_revisions_tenant_catalog_id",
        ),
        Index(
            "uq_catalog_revisions_catalog_digest",
            "tenant_id",
            "catalog_id",
            "content_sha256",
            unique=True,
            postgresql_where=text("source_format IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_id"],
            ["catalogs.tenant_id", "catalogs.id"],
            name="fk_catalog_revisions_catalog_same_tenant",
            ondelete="RESTRICT",
        ),
        CheckConstraint("revision_number > 0", name="ck_catalog_revisions_positive_number"),
        CheckConstraint(
            "source_format IS NULL OR source_format IN ('json', 'yaml')",
            name="ck_catalog_revisions_source_format",
        ),
        CheckConstraint(
            "content_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_catalog_revisions_sha256_format",
        ),
        CheckConstraint(
            "(lifecycle_status = 'draft' AND published_at IS NULL) OR "
            "(lifecycle_status = 'published' AND published_at IS NOT NULL)",
            name="ck_catalog_revisions_published_at",
        ),
        Index("ix_catalog_revisions_tenant_catalog", "tenant_id", "catalog_id"),
        Index("ix_catalog_revisions_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_number: Mapped[int] = mapped_column(Integer, nullable=False)
    lifecycle_status: Mapped[str] = mapped_column(String(16), nullable=False)
    oscal_document_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_version: Mapped[str] = mapped_column(String(32), nullable=False)
    source_version: Mapped[str | None] = mapped_column(String(255))
    source_format: Mapped[str | None] = mapped_column(String(16))
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CatalogGroupIndexRecord(Base):
    __tablename__ = "catalog_group_indexes"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "catalog_revision_id",
            "id",
            name="uq_group_indexes_scope_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "catalog_revision_id",
            "structural_path",
            name="uq_group_indexes_revision_path",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_revision_id"],
            ["catalog_revisions.tenant_id", "catalog_revisions.id"],
            name="fk_group_indexes_revision_same_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_revision_id", "parent_group_id"],
            [
                "catalog_group_indexes.tenant_id",
                "catalog_group_indexes.catalog_revision_id",
                "catalog_group_indexes.id",
            ],
            name="fk_group_indexes_parent_same_revision",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_group_indexes_revision_order",
            "tenant_id",
            "catalog_revision_id",
            "display_order",
        ),
        Index(
            "ix_group_indexes_revision_parent",
            "tenant_id",
            "catalog_revision_id",
            "parent_group_id",
            "display_order",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_group_id: Mapped[str | None] = mapped_column(String(255))
    parent_group_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    structural_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)


class CatalogControlIndexRecord(Base):
    __tablename__ = "catalog_control_indexes"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "catalog_revision_id",
            "id",
            name="uq_control_indexes_scope_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "catalog_revision_id",
            "oscal_control_id",
            name="uq_control_indexes_revision_oscal_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "catalog_revision_id",
            "structural_path",
            name="uq_control_indexes_revision_path",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_revision_id"],
            ["catalog_revisions.tenant_id", "catalog_revisions.id"],
            name="fk_control_indexes_revision_same_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_revision_id", "parent_control_id"],
            [
                "catalog_control_indexes.tenant_id",
                "catalog_control_indexes.catalog_revision_id",
                "catalog_control_indexes.id",
            ],
            name="fk_control_indexes_parent_same_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_revision_id", "group_id"],
            [
                "catalog_group_indexes.tenant_id",
                "catalog_group_indexes.catalog_revision_id",
                "catalog_group_indexes.id",
            ],
            name="fk_control_indexes_group_same_revision",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_control_indexes_revision_order",
            "tenant_id",
            "catalog_revision_id",
            "display_order",
        ),
        Index(
            "ix_control_indexes_revision_parent",
            "tenant_id",
            "catalog_revision_id",
            "parent_control_id",
            "display_order",
        ),
        Index(
            "ix_control_indexes_revision_group",
            "tenant_id",
            "catalog_revision_id",
            "group_id",
            "display_order",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_control_id: Mapped[str] = mapped_column(String(255), nullable=False)
    parent_control_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    group_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    title: Mapped[str] = mapped_column(Text, nullable=False)
    structural_path: Mapped[str] = mapped_column(String(2048), nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)


class ProfileRecord(Base):
    __tablename__ = "profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_profiles_tenant_id"),
        Index("ix_profiles_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class ProfileImportRecord(Base):
    __tablename__ = "profile_imports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "profile_id", "id", name="uq_profile_import_identity"),
        UniqueConstraint(
            "tenant_id",
            "profile_id",
            "id",
            "catalog_id",
            "revision_id",
            name="uq_profile_import_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "profile_id"],
            ["profiles.tenant_id", "profiles.id"],
            name="fk_profile_import_profile",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_id", "revision_id"],
            ["catalog_revisions.tenant_id", "catalog_revisions.catalog_id", "catalog_revisions.id"],
            name="fk_profile_import_revision",
            ondelete="RESTRICT",
        ),
        CheckConstraint("position >= 0", name="ck_profile_import_position"),
        Index("ix_profile_imports_profile", "tenant_id", "profile_id"),
        Index("ix_profile_imports_revision", "tenant_id", "revision_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    profile_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[bool] = mapped_column(nullable=False)


class MappingCollectionRecord(Base):
    __tablename__ = "mapping_collections"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_mapping_collections_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_mapping_collections_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["created_by"], ["user_identities.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["updated_by"], ["user_identities.id"], ondelete="RESTRICT"),
        Index("ix_mapping_collections_tenant_updated", "tenant_id", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class MappingMemberRecord(Base):
    __tablename__ = "mapping_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "collection_id"],
            ["mapping_collections.tenant_id", "mapping_collections.id"],
            name="fk_mapping_members_collection",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_id", "revision_id"],
            ["catalog_revisions.tenant_id", "catalog_revisions.catalog_id", "catalog_revisions.id"],
            name="fk_mapping_members_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "revision_id", "control_id"],
            [
                "catalog_control_indexes.tenant_id",
                "catalog_control_indexes.catalog_revision_id",
                "catalog_control_indexes.oscal_control_id",
            ],
            name="fk_mapping_members_control",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "side IN ('source', 'target')",
            name="ck_mapping_members_side",
        ),
        CheckConstraint(
            "(member_type = 'control' AND control_id = oscal_member_id) OR "
            "(member_type = 'statement' AND control_id IS NULL)",
            name="ck_mapping_members_member_type",
        ),
        Index(
            "ix_mapping_members_related_control",
            "tenant_id",
            "revision_id",
            "member_type",
            "oscal_member_id",
        ),
        Index(
            "ix_mapping_members_entry",
            "tenant_id",
            "collection_id",
            "mapping_uuid",
            "entry_uuid",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    collection_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    mapping_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    entry_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    side: Mapped[str] = mapped_column(String(8), nullable=False)
    member_type: Mapped[str] = mapped_column(String(16), nullable=False)
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_member_id: Mapped[str] = mapped_column(String(255), nullable=False)
    control_id: Mapped[str | None] = mapped_column(String(255))


class ControlImplementationRecord(Base):
    __tablename__ = "control_implementations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_implementations_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "system_id",
            "system_component_id",
            "catalog_id",
            "revision_id",
            "oscal_control_id",
            name="uq_implementations_ssp_association",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_id", "revision_id"],
            ["catalog_revisions.tenant_id", "catalog_revisions.catalog_id", "catalog_revisions.id"],
            name="fk_implementations_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "revision_id", "oscal_control_id"],
            [
                "catalog_control_indexes.tenant_id",
                "catalog_control_indexes.catalog_revision_id",
                "catalog_control_indexes.oscal_control_id",
            ],
            name="fk_implementations_control",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_implementations_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            ["information_systems.tenant_id", "information_systems.id"],
            name="fk_implementations_system",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_id", "system_component_id"],
            [
                "system_components.tenant_id",
                "system_components.system_id",
                "system_components.id",
            ],
            name="fk_implementations_system_component",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "profile_id"],
            ["profiles.tenant_id", "profiles.id"],
            name="fk_implementations_profile",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "profile_id", "profile_import_id", "catalog_id", "revision_id"],
            [
                "profile_imports.tenant_id",
                "profile_imports.profile_id",
                "profile_imports.id",
                "profile_imports.catalog_id",
                "profile_imports.revision_id",
            ],
            name="fk_implementations_profile_import",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "profile_import_id IS NULL OR profile_id IS NOT NULL",
            name="ck_implementation_import_profile",
        ),
        CheckConstraint(
            "system_component_id IS NULL OR system_id IS NOT NULL",
            name="ck_implementation_component_requires_system",
        ),
        CheckConstraint(
            "oscal_implementation_status IS NULL OR oscal_implementation_status IN "
            "('implemented', 'partial', 'planned', 'alternative', 'not-applicable')",
            name="ck_implementation_oscal_status",
        ),
        CheckConstraint(
            "oscal_implementation_status NOT IN ('planned', 'alternative', 'not-applicable') "
            "OR coalesce(length(trim(oscal_status_explanation)), 0) > 0",
            name="ck_implementation_oscal_status_explanation",
        ),
        CheckConstraint(
            "oscal_implementation_status IS NOT NULL OR oscal_status_explanation IS NULL",
            name="ck_implementation_oscal_explanation_requires_status",
        ),
        ForeignKeyConstraint(["created_by"], ["user_identities.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["updated_by"], ["user_identities.id"], ondelete="RESTRICT"),
        CheckConstraint(
            "status IN ('not_started', 'in_progress', 'implemented', 'not_applicable')",
            name="ck_implementations_status",
        ),
        Index("ix_implementations_tenant_profile", "tenant_id", "profile_id"),
        Index("ix_implementations_tenant_organization", "tenant_id", "organization_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    # PO decision B (29.1c4a, migration c6d4a8e2f0b1): every implementation is created
    # unbound; the binding is a later write-once NULL->value UPDATE (SSP association).
    # The runtime has no INSERT privilege on these columns and trigger
    # trg_implementation_created_unbound rejects bound INSERTs for every role. FetchedValue
    # (no DDL default; the column default stays NULL) keeps the ORM from rendering an
    # explicit NULL for them in INSERT statements, which the column ACL would refuse.
    system_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), server_default=FetchedValue()
    )
    system_component_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), server_default=FetchedValue()
    )
    profile_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    profile_import_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_control_id: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    oscal_implementation_status: Mapped[str | None] = mapped_column(String(32))
    oscal_status_explanation: Mapped[str | None] = mapped_column(Text)
    evidence_references: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # ADR 0029 §7 (29.1c4a): database-controlled and immutable; always false before the
    # Package 2 activation (trigger trg_implementation_provenance). Never part of a runtime
    # INSERT or UPDATE (no column privilege); FetchedValue keeps the ORM from rendering it.
    provenance_complete: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=FetchedValue()
    )

    __mapper_args__ = {"version_id_col": concurrency_version}


class ImplementationResponsibilityRecord(Base):
    """Operational responsibility assignment (ADR 0029 §6 D1, §7, §9.8; milestone 29.1c3).

    ``id`` permanently fixes tenant, implementation, kind, role and optional assignee
    (database trigger ``trg_implementation_responsibility_lifecycle``). Removal sets
    ``removed_at`` once (terminal tombstone); rows are never deleted. ``decision_state`` is
    ``pending``/``confirmed``/``declined`` for named assignments and NULL for role-only ones;
    before the Package 2 activation it is always ``pending`` and supplied by the database.
    Not an OSCAL responsible-party/role and never serialized into OSCAL.
    """

    __tablename__ = "implementation_responsibilities"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "implementation_id"],
            ["control_implementations.tenant_id", "control_implementations.id"],
            name="fk_responsibilities_implementation",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "user_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.user_id"],
            name="fk_responsibilities_membership",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "kind IN ('accountable', 'responsible', 'participant')",
            name="ck_responsibilities_kind",
        ),
        CheckConstraint(
            "decision_state IS NULL OR decision_state IN ('pending', 'confirmed', 'declined')",
            name="ck_responsibilities_decision_state",
        ),
        CheckConstraint(
            "(user_id IS NULL) = (decision_state IS NULL)",
            name="ck_responsibilities_decision_shape",
        ),
        Index(
            "uq_implementation_responsibilities_active",
            "tenant_id",
            "implementation_id",
            "kind",
            "user_id",
            "role",
            unique=True,
            postgresql_where=text("removed_at IS NULL"),
            postgresql_nulls_not_distinct=True,
        ),
        Index(
            "ix_implementation_responsibilities_implementation", "tenant_id", "implementation_id"
        ),
        # Parent key of fk_participation_events_responsibility (29.1c4a).
        UniqueConstraint(
            "tenant_id",
            "id",
            "implementation_id",
            "kind",
            "role",
            name="uq_implementation_responsibilities_event_identity",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    implementation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    role: Mapped[str] = mapped_column(String(255), nullable=False)
    # Database-controlled: never part of the runtime INSERT (no INSERT privilege on either
    # column). FetchedValue keeps the ORM from rendering explicit NULLs. decision_state is
    # supplied by the lifecycle trigger; removed_at is set only by a removal UPDATE.
    decision_state: Mapped[str | None] = mapped_column(String(16), server_default=FetchedValue())
    removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=FetchedValue()
    )


class ComponentDefinitionRecord(Base):
    __tablename__ = "component_definitions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_component_definitions_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_component_definitions_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(["created_by"], ["user_identities.id"], ondelete="RESTRICT"),
        ForeignKeyConstraint(["updated_by"], ["user_identities.id"], ondelete="RESTRICT"),
        Index("ix_component_definitions_tenant_updated", "tenant_id", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class ComponentDefinitionComponentRecord(Base):
    __tablename__ = "component_definition_components"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "document_id", "id", name="uq_component_definition_component_identity"
        ),
        UniqueConstraint(
            "tenant_id",
            "document_id",
            "oscal_component_uuid",
            name="uq_component_definition_component_oscal_uuid",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id"],
            ["component_definitions.tenant_id", "component_definitions.id"],
            name="fk_component_definition_component_document",
            ondelete="CASCADE",
        ),
        Index("ix_component_definition_components_document", "tenant_id", "document_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_component_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)


class ComponentDefinitionSourceRecord(Base):
    __tablename__ = "component_definition_sources"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "component_id",
            "control_implementation_uuid",
            "implemented_requirement_uuid",
            name="uq_component_definition_source_requirement",
        ),
        UniqueConstraint(
            "tenant_id",
            "component_id",
            "catalog_id",
            "revision_id",
            "oscal_control_id",
            name="uq_component_definition_source_control",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "document_id", "component_id"],
            [
                "component_definition_components.tenant_id",
                "component_definition_components.document_id",
                "component_definition_components.id",
            ],
            name="fk_component_definition_source_component",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_id", "revision_id"],
            [
                "catalog_revisions.tenant_id",
                "catalog_revisions.catalog_id",
                "catalog_revisions.id",
            ],
            name="fk_component_definition_source_revision",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "revision_id", "oscal_control_id"],
            [
                "catalog_control_indexes.tenant_id",
                "catalog_control_indexes.catalog_revision_id",
                "catalog_control_indexes.oscal_control_id",
            ],
            name="fk_component_definition_source_control",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_component_definition_sources_control",
            "tenant_id",
            "catalog_id",
            "revision_id",
            "oscal_control_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    component_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    control_implementation_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    implemented_requirement_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_control_id: Mapped[str] = mapped_column(String(255), nullable=False)


class InformationSystemRecord(Base):
    __tablename__ = "information_systems"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_information_systems_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_information_systems_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_information_systems_organization",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["created_by"],
            ["user_identities.id"],
            name="fk_information_systems_created_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["updated_by"],
            ["user_identities.id"],
            name="fk_information_systems_updated_by",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "operational_status IS NULL OR operational_status IN "
            "('operational', 'under-development', 'under-major-modification', "
            "'disposition', 'other')",
            name="ck_information_systems_status",
        ),
        CheckConstraint(
            "operational_status != 'other' OR coalesce(length(trim(status_remarks)), 0) > 0",
            name="ck_information_systems_other_status_remarks",
        ),
        Index("ix_information_systems_tenant_updated", "tenant_id", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    system_boundary: Mapped[str | None] = mapped_column(Text)
    system_ids: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    information_types: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    operational_status: Mapped[str | None] = mapped_column(String(32))
    status_remarks: Mapped[str | None] = mapped_column(Text)
    security_sensitivity_level: Mapped[str | None] = mapped_column(String(255))
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class SystemJournalHeadRecord(Base):
    """Participation journal head of one System (ADR 0029 §7; milestone 29.1c4a).

    Owner-controlled: the runtime and provisioner roles have no privilege on this table.
    Initialized by the database (``trg_system_journal_head_initialize``) in the same statement
    as the System insert: ``legacy_gap`` at position 0 before the Package 2 activation.
    ``coverage_origin`` is immutable history (complete capture present when the System was
    created), not the effective coverage at a later cut-off.
    """

    __tablename__ = "system_journal_heads"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            ["information_systems.tenant_id", "information_systems.id"],
            name="fk_system_journal_heads_system",
            ondelete="RESTRICT",
        ),
        CheckConstraint("last_position >= 0", name="ck_system_journal_heads_position"),
        CheckConstraint(
            "coverage_origin IN ('legacy_gap', 'complete')",
            name="ck_system_journal_heads_coverage_origin",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    system_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    last_position: Mapped[int] = mapped_column(BigInteger, nullable=False)
    coverage_origin: Mapped[str] = mapped_column(String(16), nullable=False)


class ParticipationEventRecord(Base):
    """Append-only structural participation fact (ADR 0029 §7; milestone 29.1c4a schema).

    Owner-controlled and empty before the coordinated activation: no writer appends events
    in 29.1c4a. Shape constraints mirror migrations f3b8c2d6a9e4 and c6d4a8e2f0b1 (the
    migrations are authoritative); see ``docs/architecture/participation-journal.md``.
    """

    __tablename__ = "participation_events"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "system_id",
            "system_position",
            name="uq_participation_events_system_position",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            ["system_journal_heads.tenant_id", "system_journal_heads.system_id"],
            name="fk_participation_events_head",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "implementation_id"],
            ["control_implementations.tenant_id", "control_implementations.id"],
            name="fk_participation_events_implementation",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [
                "tenant_id",
                "responsibility_id",
                "implementation_id",
                "assignment_kind",
                "assignment_role",
            ],
            [
                "implementation_responsibilities.tenant_id",
                "implementation_responsibilities.id",
                "implementation_responsibilities.implementation_id",
                "implementation_responsibilities.kind",
                "implementation_responsibilities.role",
            ],
            name="fk_participation_events_responsibility",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_id", "system_id"],
            [
                "system_security_plans.tenant_id",
                "system_security_plans.id",
                "system_security_plans.system_id",
            ],
            name="fk_participation_events_plan",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["actor_id", "actor_kind"],
            ["user_identities.id", "user_identities.actor_kind"],
            name="fk_participation_events_actor",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "subject_type IN ('information_system', 'system_component', "
            "'control_implementation', 'implementation_responsibility', "
            "'system_security_plan', 'system_security_plan_implementation', "
            "'assessment_plan', 'assessment_result')",
            name="ck_participation_events_subject_type",
        ),
        CheckConstraint(
            "operation IN ('insert', 'update', 'delete')", name="ck_participation_events_operation"
        ),
        CheckConstraint(
            "event_category IN ('content', 'first_binding', 'responsibility', 'association')",
            name="ck_participation_events_category",
        ),
        CheckConstraint(
            "actor_kind IN ('human', 'technical')", name="ck_participation_events_actor_kind"
        ),
        CheckConstraint(
            "operation_label ~ '^[a-z][a-z0-9_]*([.:][a-z][a-z0-9_]*)*$'",
            name="ck_participation_events_operation_label",
        ),
        CheckConstraint(
            "(system_id IS NULL) = (system_position IS NULL) "
            "AND (system_position IS NULL OR system_position > 0)",
            name="ck_participation_events_position",
        ),
        CheckConstraint(
            "system_id IS NOT NULL OR (implementation_id IS NOT NULL AND subject_type IN "
            "('control_implementation', 'implementation_responsibility'))",
            name="ck_participation_events_routing",
        ),
        CheckConstraint(
            "(event_category = 'content' AND subject_type IN ('information_system', "
            "'system_component', 'control_implementation', 'system_security_plan', "
            "'assessment_plan', 'assessment_result')) "
            "OR (event_category = 'first_binding' AND subject_type = 'control_implementation' "
            "AND operation = 'update') "
            "OR (event_category = 'responsibility' "
            "AND subject_type = 'implementation_responsibility' "
            "AND operation IN ('insert', 'update')) "
            "OR (event_category = 'association' "
            "AND subject_type = 'system_security_plan_implementation' "
            "AND operation IN ('insert', 'delete'))",
            name="ck_participation_events_subject_category",
        ),
        CheckConstraint(
            "CASE WHEN subject_type = 'control_implementation' "
            "THEN implementation_id IS NOT NULL AND implementation_id = subject_id "
            "WHEN subject_type IN ('implementation_responsibility', "
            "'system_security_plan_implementation') THEN implementation_id IS NOT NULL "
            "ELSE implementation_id IS NULL END",
            name="ck_participation_events_implementation",
        ),
        CheckConstraint(
            "subject_type <> 'information_system' "
            "OR (system_id IS NOT NULL AND system_id = subject_id)",
            name="ck_participation_events_system_subject",
        ),
        CheckConstraint(
            "CASE WHEN subject_type = 'system_security_plan' "
            "THEN system_security_plan_id IS NOT NULL AND system_security_plan_id = subject_id "
            "WHEN subject_type = 'system_security_plan_implementation' "
            "THEN system_security_plan_id IS NOT NULL "
            "ELSE system_security_plan_id IS NULL END",
            name="ck_participation_events_plan",
        ),
        CheckConstraint(
            "CASE WHEN event_category = 'content' THEN changed_columns IS NOT NULL "
            "AND coalesce(array_ndims(changed_columns), 1) = 1 "
            "AND array_position(changed_columns, NULL) IS NULL "
            "AND NOT changed_columns && "
            "ARRAY['updated_at', 'updated_by', 'concurrency_version']::text[] "
            "AND (cardinality(changed_columns) = 0 OR (array_to_string(changed_columns, ',') "
            "~ '^[a-z][a-z0-9_]*(,[a-z][a-z0-9_]*)*$' "
            "AND string_to_array(array_to_string(changed_columns, ','), ',') = changed_columns "
            # PO decision A (migration c6d4a8e2f0b1): a set, so no identifier twice. Elements
            # are separator-free identifiers (previous terms), hence a repeated
            # comma-delimited token in the delimited form is exactly a duplicate element.
            "AND (',' || array_to_string(changed_columns, ',') || ',') "
            "!~ ',([a-z][a-z0-9_]*),(.*,)?\\1,')) "
            "AND (operation <> 'update' OR cardinality(changed_columns) > 0) "
            "ELSE changed_columns IS NULL END",
            name="ck_participation_events_changed_columns",
        ),
        CheckConstraint(
            "CASE WHEN event_category = 'first_binding' "
            "THEN system_id IS NOT NULL AND system_position IS NOT NULL "
            "AND binding_coverage IS NOT NULL AND binding_coverage IN ('complete', 'gap') "
            "ELSE binding_coverage IS NULL END",
            name="ck_participation_events_binding",
        ),
        CheckConstraint(
            "CASE WHEN event_category = 'responsibility' "
            "THEN responsibility_id IS NOT NULL AND responsibility_id = subject_id "
            "AND responsibility_transition IS NOT NULL AND assignment_kind IS NOT NULL "
            "AND assignment_role IS NOT NULL "
            "AND assignment_kind IN ('accountable', 'responsible', 'participant') "
            "AND (old_decision_state IS NULL "
            "OR old_decision_state IN ('pending', 'confirmed', 'declined')) "
            "AND (new_decision_state IS NULL "
            "OR new_decision_state IN ('pending', 'confirmed', 'declined')) "
            "ELSE responsibility_id IS NULL AND responsibility_transition IS NULL "
            "AND assignment_kind IS NULL AND assignment_role IS NULL "
            "AND assignee_user_id IS NULL AND old_decision_state IS NULL "
            "AND new_decision_state IS NULL END",
            name="ck_participation_events_responsibility",
        ),
        CheckConstraint(
            "event_category <> 'responsibility' OR CASE responsibility_transition "
            "WHEN 'created' THEN operation = 'insert' AND old_decision_state IS NULL "
            "AND CASE WHEN assignee_user_id IS NULL THEN new_decision_state IS NULL "
            "ELSE new_decision_state IS NOT NULL "
            "AND new_decision_state IN ('pending', 'confirmed') END "
            "WHEN 'confirmed' THEN operation = 'update' AND assignee_user_id IS NOT NULL "
            "AND old_decision_state IS NOT NULL AND old_decision_state = 'pending' "
            "AND new_decision_state IS NOT NULL AND new_decision_state = 'confirmed' "
            "WHEN 'declined' THEN operation = 'update' AND assignee_user_id IS NOT NULL "
            "AND old_decision_state IS NOT NULL AND old_decision_state = 'pending' "
            "AND new_decision_state IS NOT NULL AND new_decision_state = 'declined' "
            "WHEN 'removed' THEN operation = 'update' "
            "AND old_decision_state IS NOT DISTINCT FROM new_decision_state "
            "AND (assignee_user_id IS NULL) = (old_decision_state IS NULL) "
            "ELSE false END",
            name="ck_participation_events_responsibility_transition",
        ),
        # Typed subject references (29.1c4a correction, migration c6d4a8e2f0b1): tenant- and
        # System-scoped composite FKs to subjects without supported physical deletion.
        ForeignKeyConstraint(
            ["tenant_id", "system_id", "system_component_id"],
            ["system_components.tenant_id", "system_components.system_id", "system_components.id"],
            name="fk_participation_events_component",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_plan_id", "system_id"],
            ["assessment_plans.tenant_id", "assessment_plans.id", "assessment_plans.system_id"],
            name="fk_participation_events_assessment_plan",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_result_id", "system_id"],
            [
                "assessment_results.tenant_id",
                "assessment_results.id",
                "assessment_results.system_id",
            ],
            name="fk_participation_events_assessment_result",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "CASE WHEN subject_type = 'system_component' "
            "THEN system_component_id IS NOT NULL AND system_component_id = subject_id "
            "ELSE system_component_id IS NULL END",
            name="ck_participation_events_component",
        ),
        CheckConstraint(
            "CASE WHEN subject_type = 'assessment_plan' "
            "THEN assessment_plan_id IS NOT NULL AND assessment_plan_id = subject_id "
            "ELSE assessment_plan_id IS NULL END",
            name="ck_participation_events_assessment_plan",
        ),
        CheckConstraint(
            "CASE WHEN subject_type = 'assessment_result' "
            "THEN assessment_result_id IS NOT NULL AND assessment_result_id = subject_id "
            "ELSE assessment_result_id IS NULL END",
            name="ck_participation_events_assessment_result",
        ),
        Index(
            "uq_participation_events_first_binding",
            "tenant_id",
            "implementation_id",
            unique=True,
            postgresql_where=text("event_category = 'first_binding'"),
        ),
        Index(
            "uq_participation_events_association",
            "tenant_id",
            "subject_id",
            "operation",
            unique=True,
            postgresql_where=text("event_category = 'association'"),
        ),
        Index("ix_participation_events_implementation", "tenant_id", "implementation_id"),
        Index("ix_participation_events_actor", "actor_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    system_position: Mapped[int | None] = mapped_column(BigInteger)
    implementation_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    subject_type: Mapped[str] = mapped_column(String(48), nullable=False)
    subject_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operation: Mapped[str] = mapped_column(String(8), nullable=False)
    event_category: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    operation_label: Mapped[str] = mapped_column(String(128), nullable=False)
    changed_columns: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    binding_coverage: Mapped[str | None] = mapped_column(String(16))
    responsibility_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    responsibility_transition: Mapped[str | None] = mapped_column(String(16))
    assignment_kind: Mapped[str | None] = mapped_column(String(16))
    assignment_role: Mapped[str | None] = mapped_column(String(255))
    assignee_user_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    old_decision_state: Mapped[str | None] = mapped_column(String(16))
    new_decision_state: Mapped[str | None] = mapped_column(String(16))
    system_security_plan_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=FetchedValue()
    )
    # Typed subject references (c6d4a8e2f0b1): set to subject_id exactly for their subject type.
    system_component_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    assessment_plan_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    assessment_result_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))


class ComponentDefinitionSnapshotRecord(Base):
    __tablename__ = "component_definition_snapshots"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_component_definition_snapshots_tenant_id"),
        UniqueConstraint(
            "tenant_id", "content_sha256", name="uq_component_definition_snapshots_digest"
        ),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_component_definition_snapshots_tenant",
            ondelete="RESTRICT",
        ),
        Index("ix_component_definition_snapshots_created", "tenant_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_document_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)
    diagnostics: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SystemComponentRecord(Base):
    __tablename__ = "system_components"
    __table_args__ = (
        UniqueConstraint("tenant_id", "system_id", "id", name="uq_system_components_identity"),
        UniqueConstraint(
            "tenant_id", "system_id", "oscal_component_uuid", name="uq_system_components_oscal_uuid"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            ["information_systems.tenant_id", "information_systems.id"],
            name="fk_system_components_system",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_snapshot_id"],
            ["component_definition_snapshots.tenant_id", "component_definition_snapshots.id"],
            name="fk_system_components_source_snapshot",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["created_by"],
            ["user_identities.id"],
            name="fk_system_components_created_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["updated_by"],
            ["user_identities.id"],
            name="fk_system_components_updated_by",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "(source_snapshot_id IS NULL AND source_component_uuid IS NULL) OR "
            "(source_snapshot_id IS NOT NULL AND source_component_uuid IS NOT NULL)",
            name="ck_system_components_source_identity",
        ),
        Index("ix_system_components_system_created", "tenant_id", "system_id", "created_at"),
        Index(
            "uq_system_components_this_system",
            "tenant_id",
            "system_id",
            unique=True,
            postgresql_where=text("is_system_component"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_component_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    source_snapshot_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    source_component_uuid: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    is_system_component: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    component: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class SystemSecurityPlanRecord(Base):
    __tablename__ = "system_security_plans"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_system_security_plans_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "system_id",
            "catalog_id",
            "revision_id",
            name="uq_system_security_plans_context",
        ),
        # ADR 0029 §9.1 parent keys: AP (tenant, ssp, system) and SSP version baseline.
        UniqueConstraint("tenant_id", "id", "system_id", name="uq_system_security_plans_system"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "catalog_id",
            "revision_id",
            name="uq_system_security_plans_baseline",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            ["information_systems.tenant_id", "information_systems.id"],
            name="fk_system_security_plans_system",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_id", "revision_id"],
            ["catalog_revisions.tenant_id", "catalog_revisions.catalog_id", "catalog_revisions.id"],
            name="fk_system_security_plans_baseline",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["created_by"],
            ["user_identities.id"],
            name="fk_system_security_plans_created_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["updated_by"],
            ["user_identities.id"],
            name="fk_system_security_plans_updated_by",
            ondelete="RESTRICT",
        ),
        Index("ix_system_security_plans_system_updated", "tenant_id", "system_id", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    control_implementation_description: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class SystemSecurityPlanVersionRecord(Base):
    __tablename__ = "system_security_plan_versions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_system_security_plan_versions_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "system_security_plan_id",
            name="uq_system_security_plan_versions_identity",
        ),
        UniqueConstraint(
            "tenant_id",
            "system_security_plan_id",
            "content_sha256",
            name="uq_system_security_plan_versions_digest",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_id"],
            ["system_security_plans.tenant_id", "system_security_plans.id"],
            name="fk_system_security_plan_versions_plan",
            ondelete="RESTRICT",
        ),
        # ADR 0029 §9.1: a version's catalog/revision is its parent SSP's baseline.
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_id", "catalog_id", "revision_id"],
            [
                "system_security_plans.tenant_id",
                "system_security_plans.id",
                "system_security_plans.catalog_id",
                "system_security_plans.revision_id",
            ],
            name="fk_system_security_plan_versions_plan_baseline",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "catalog_id", "revision_id"],
            ["catalog_revisions.tenant_id", "catalog_revisions.catalog_id", "catalog_revisions.id"],
            name="fk_system_security_plan_versions_baseline",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_system_security_plan_versions_plan_created",
            "tenant_id",
            "system_security_plan_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_security_plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_document_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_version: Mapped[str] = mapped_column(String(32), nullable=False)
    document_version: Mapped[str] = mapped_column(String(64), nullable=False)
    last_modified: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)
    diagnostics: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AssessmentPlanRecord(Base):
    __tablename__ = "assessment_plans"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assessment_plans_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "system_id",
            "system_security_plan_id",
            "system_security_plan_version_id",
            name="uq_assessment_plans_context",
        ),
        # ADR 0029 §9.2/§9.3 parent keys for AP versions and ARs.
        UniqueConstraint("tenant_id", "id", "system_id", name="uq_assessment_plans_system"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "system_security_plan_version_id",
            "assessment_type",
            name="uq_assessment_plans_version_pin",
        ),
        CheckConstraint(
            "assessment_type IN ('self_assessment', 'independence_claimed', 'legacy_unclassified')",
            name="ck_assessment_plans_assessment_type",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            ["information_systems.tenant_id", "information_systems.id"],
            name="fk_assessment_plans_system",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_id"],
            ["system_security_plans.tenant_id", "system_security_plans.id"],
            name="fk_assessment_plans_ssp",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_version_id"],
            ["system_security_plan_versions.tenant_id", "system_security_plan_versions.id"],
            name="fk_assessment_plans_ssp_version",
            ondelete="RESTRICT",
        ),
        # ADR 0029 §9.1: the SSP belongs to the AP's System; the pin belongs to that SSP.
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_id", "system_id"],
            [
                "system_security_plans.tenant_id",
                "system_security_plans.id",
                "system_security_plans.system_id",
            ],
            name="fk_assessment_plans_ssp_system",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_version_id", "system_security_plan_id"],
            [
                "system_security_plan_versions.tenant_id",
                "system_security_plan_versions.id",
                "system_security_plan_versions.system_security_plan_id",
            ],
            name="fk_assessment_plans_ssp_version_pin",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["created_by"],
            ["user_identities.id"],
            name="fk_assessment_plans_created_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["updated_by"],
            ["user_identities.id"],
            name="fk_assessment_plans_updated_by",
            ondelete="RESTRICT",
        ),
        Index("ix_assessment_plans_system_updated", "tenant_id", "system_id", "updated_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_security_plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_security_plan_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    # ADR 0029 §4: immutable relational classification; no column default (explicit writer).
    assessment_type: Mapped[str] = mapped_column(String(32), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    working_data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class AssessmentPlanVersionRecord(Base):
    __tablename__ = "assessment_plan_versions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assessment_plan_versions_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "assessment_plan_id",
            name="uq_assessment_plan_versions_identity",
        ),
        UniqueConstraint(
            "tenant_id",
            "assessment_plan_id",
            "content_sha256",
            name="uq_assessment_plan_versions_digest",
        ),
        CheckConstraint(
            "assessment_type IN ('self_assessment', 'independence_claimed', 'legacy_unclassified')",
            name="ck_assessment_plan_versions_assessment_type",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_plan_id"],
            ["assessment_plans.tenant_id", "assessment_plans.id"],
            name="fk_assessment_plan_versions_plan",
            ondelete="RESTRICT",
        ),
        # ADR 0029 §9.2: a version keeps its parent's exact SSP-version pin and type.
        ForeignKeyConstraint(
            [
                "tenant_id",
                "assessment_plan_id",
                "system_security_plan_version_id",
                "assessment_type",
            ],
            [
                "assessment_plans.tenant_id",
                "assessment_plans.id",
                "assessment_plans.system_security_plan_version_id",
                "assessment_plans.assessment_type",
            ],
            name="fk_assessment_plan_versions_plan_pin",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_version_id"],
            ["system_security_plan_versions.tenant_id", "system_security_plan_versions.id"],
            name="fk_assessment_plan_versions_ssp_version",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_assessment_plan_versions_plan_created",
            "tenant_id",
            "assessment_plan_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    assessment_plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_security_plan_version_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False
    )
    # Inherited from the parent AP (composite FK); never selected independently.
    assessment_type: Mapped[str] = mapped_column(String(32), nullable=False)
    oscal_document_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_version: Mapped[str] = mapped_column(String(32), nullable=False)
    document_version: Mapped[str] = mapped_column(String(64), nullable=False)
    last_modified: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)
    diagnostics: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AssessmentResultRecord(Base):
    __tablename__ = "assessment_results"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assessment_results_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "system_id",
            "assessment_plan_id",
            "assessment_plan_version_id",
            name="uq_assessment_results_context",
        ),
        # ADR 0029 §9.4 parent key for AR versions.
        UniqueConstraint(
            "tenant_id",
            "id",
            "assessment_plan_version_id",
            name="uq_assessment_results_plan_version",
        ),
        # Parent key of fk_participation_events_assessment_result (29.1c4a correction).
        UniqueConstraint("tenant_id", "id", "system_id", name="uq_assessment_results_system"),
        ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            ["information_systems.tenant_id", "information_systems.id"],
            name="fk_assessment_results_system",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_plan_id"],
            ["assessment_plans.tenant_id", "assessment_plans.id"],
            name="fk_assessment_results_plan",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_plan_version_id"],
            ["assessment_plan_versions.tenant_id", "assessment_plan_versions.id"],
            name="fk_assessment_results_plan_version",
            ondelete="RESTRICT",
        ),
        # ADR 0029 §9.3: the AP belongs to the AR's System; the pin belongs to that AP.
        ForeignKeyConstraint(
            ["tenant_id", "assessment_plan_id", "system_id"],
            [
                "assessment_plans.tenant_id",
                "assessment_plans.id",
                "assessment_plans.system_id",
            ],
            name="fk_assessment_results_plan_system",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_plan_version_id", "assessment_plan_id"],
            [
                "assessment_plan_versions.tenant_id",
                "assessment_plan_versions.id",
                "assessment_plan_versions.assessment_plan_id",
            ],
            name="fk_assessment_results_plan_version_pin",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["created_by"],
            ["user_identities.id"],
            name="fk_assessment_results_created_by",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["updated_by"],
            ["user_identities.id"],
            name="fk_assessment_results_updated_by",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_assessment_results_system_updated",
            "tenant_id",
            "system_id",
            "updated_at",
        ),
        Index(
            "uq_assessment_results_source_document_uuid",
            "tenant_id",
            "source_document_uuid",
            unique=True,
            postgresql_where=text("source_document_uuid IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    assessment_plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    assessment_plan_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    working_data: Mapped[dict] = mapped_column(JSONB, nullable=False)
    source_document_uuid: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    source_content_sha256: Mapped[str | None] = mapped_column(String(64))
    source_provenance: Mapped[dict | None] = mapped_column(JSONB)
    created_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    concurrency_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    __mapper_args__ = {"version_id_col": concurrency_version}


class AssessmentResultVersionRecord(Base):
    __tablename__ = "assessment_result_versions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assessment_result_versions_tenant_id"),
        UniqueConstraint(
            "tenant_id",
            "id",
            "assessment_result_id",
            name="uq_assessment_result_versions_identity",
        ),
        UniqueConstraint(
            "tenant_id",
            "assessment_result_id",
            "content_sha256",
            name="uq_assessment_result_versions_digest",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_result_id"],
            ["assessment_results.tenant_id", "assessment_results.id"],
            name="fk_assessment_result_versions_result",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_plan_version_id"],
            ["assessment_plan_versions.tenant_id", "assessment_plan_versions.id"],
            name="fk_assessment_result_versions_plan_version",
            ondelete="RESTRICT",
        ),
        # ADR 0029 §9.4: a version keeps its parent AR's exact AP-version pin.
        ForeignKeyConstraint(
            ["tenant_id", "assessment_result_id", "assessment_plan_version_id"],
            [
                "assessment_results.tenant_id",
                "assessment_results.id",
                "assessment_results.assessment_plan_version_id",
            ],
            name="fk_assessment_result_versions_result_pin",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_assessment_result_versions_result_created",
            "tenant_id",
            "assessment_result_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    assessment_result_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    assessment_plan_version_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_document_uuid: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_version: Mapped[str] = mapped_column(String(32), nullable=False)
    document_version: Mapped[str] = mapped_column(String(64), nullable=False)
    last_modified: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict] = mapped_column(JSONB, nullable=False)
    diagnostics: Mapped[list[dict]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SystemSecurityPlanImplementationRecord(Base):
    __tablename__ = "system_security_plan_implementations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "system_security_plan_id",
            "implementation_id",
            name="uq_system_security_plan_implementation",
        ),
        UniqueConstraint(
            "tenant_id",
            "system_security_plan_id",
            "oscal_control_id",
            "system_component_id",
            name="uq_system_security_plan_component_contribution",
        ),
        ForeignKeyConstraint(
            [
                "tenant_id",
                "system_security_plan_id",
                "system_id",
                "catalog_id",
                "revision_id",
            ],
            [
                "system_security_plans.tenant_id",
                "system_security_plans.id",
                "system_security_plans.system_id",
                "system_security_plans.catalog_id",
                "system_security_plans.revision_id",
            ],
            name="fk_system_security_plan_implementations_plan_context",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            [
                "tenant_id",
                "implementation_id",
                "system_id",
                "system_component_id",
                "catalog_id",
                "revision_id",
                "oscal_control_id",
            ],
            [
                "control_implementations.tenant_id",
                "control_implementations.id",
                "control_implementations.system_id",
                "control_implementations.system_component_id",
                "control_implementations.catalog_id",
                "control_implementations.revision_id",
                "control_implementations.oscal_control_id",
            ],
            name="fk_system_security_plan_implementations_record",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_id", "system_component_id"],
            [
                "system_components.tenant_id",
                "system_components.system_id",
                "system_components.id",
            ],
            name="fk_system_security_plan_implementations_component",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "revision_id", "oscal_control_id"],
            [
                "catalog_control_indexes.tenant_id",
                "catalog_control_indexes.catalog_revision_id",
                "catalog_control_indexes.oscal_control_id",
            ],
            name="fk_system_security_plan_implementations_control",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_system_security_plan_implementations_plan",
            "tenant_id",
            "system_security_plan_id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_security_plan_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    implementation_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_component_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    catalog_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    oscal_control_id: Mapped[str] = mapped_column(String(255), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
