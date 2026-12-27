# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Add tenant-scoped Technical Repository registrations and validated local pins."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "43a572d6340e"
down_revision = "e8b2f4c6d0a3"
branch_labels = None
depends_on = None

SOURCES = "technical_repository_sources"
SNAPSHOTS = "technical_repository_snapshots"
CATALOGS = "technical_repository_catalogs"
VISIBLE = "fk_technical_repository_visible_snapshot"


def upgrade() -> None:
    op.create_table(
        SOURCES,
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenants.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("locator", sa.String(512), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("ref", sa.String(192), nullable=False),
        sa.Column("roots", JSONB(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid()),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.Column("last_attempt", JSONB()),
        sa.UniqueConstraint("tenant_id", "locator", name="uq_technical_repository_locator"),
        sa.CheckConstraint("version >= 1 AND generation >= 0", name="ck_technical_repository_tokens"),
        sa.CheckConstraint(
            "(generation = 0) = (snapshot_id IS NULL) AND "
            "(snapshot_id IS NULL) = (activated_at IS NULL)",
            name="ck_technical_repository_binding",
        ),
    )
    op.create_table(
        SNAPSHOTS,
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("source_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("commit", sa.String(64), nullable=False),
        sa.Column("object_format", sa.String(8), nullable=False),
        sa.Column("ref", sa.String(192), nullable=False),
        sa.Column("roots", JSONB(), nullable=False),
        sa.Column("roots_sha256", sa.String(64), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("policy_version", sa.String(64), nullable=False),
        sa.Column("acquired_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acquired_by", sa.Uuid(), sa.ForeignKey("user_identities.id", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("catalog_count", sa.Integer(), nullable=False),
        sa.Column("total_bytes", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "source_id"], [f"{SOURCES}.tenant_id", f"{SOURCES}.id"],
                                name="fk_technical_snapshot_source", ondelete="RESTRICT"),
        sa.UniqueConstraint("tenant_id", "source_id", "commit", "roots_sha256", name="uq_technical_pin"),
        sa.CheckConstraint("total_bytes >= 0 AND catalog_count >= 0", name="ck_technical_snapshot_size"),
    )
    op.create_foreign_key(VISIBLE, SOURCES, SNAPSHOTS, ["tenant_id", "id", "snapshot_id"],
                          ["tenant_id", "source_id", "id"], ondelete="RESTRICT")
    op.create_table(
        CATALOGS,
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("source_id", sa.Uuid(), primary_key=True),
        sa.Column("snapshot_id", sa.Uuid(), primary_key=True),
        sa.Column("path", sa.String(512), primary_key=True),
        sa.Column("byte_length", sa.Integer(), nullable=False),
        sa.Column("raw_sha256", sa.String(64), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("occurrence", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id", "source_id", "snapshot_id"],
                                [f"{SNAPSHOTS}.tenant_id", f"{SNAPSHOTS}.source_id", f"{SNAPSHOTS}.id"],
                                name="fk_technical_catalog_snapshot", ondelete="RESTRICT"),
        sa.CheckConstraint("byte_length > 0 AND byte_length = octet_length(content)",
                           name="ck_technical_catalog_size"),
    )


def downgrade() -> None:
    # Do not silently destroy registered sources or retained originals.
    op.execute(f"""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM {SOURCES}) THEN
                RAISE EXCEPTION 'Technical Repository registrations must be preserved';
            END IF;
        END $$;
    """)
    op.drop_table(CATALOGS)
    op.drop_constraint(VISIBLE, SOURCES, type_="foreignkey")
    op.drop_table(SNAPSHOTS)
    op.drop_table(SOURCES)



