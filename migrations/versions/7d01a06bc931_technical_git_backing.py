"""Distinguish protected legacy originals from Git-backed Catalog occurrences."""

import sqlalchemy as sa
from alembic import op

revision = "7d01a06bc931"
down_revision = "43a572d6340e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("technical_repository_snapshots", sa.Column(
        "content_storage", sa.String(8), nullable=False, server_default="legacy",
    ))
    op.create_check_constraint("ck_technical_snapshot_storage", "technical_repository_snapshots",
                               "content_storage IN ('legacy', 'git')")
    op.add_column("technical_repository_catalogs", sa.Column(
        "storage_kind", sa.String(8), nullable=False, server_default="legacy",
    ))
    op.alter_column("technical_repository_catalogs", "content", nullable=True)
    op.drop_constraint("ck_technical_catalog_size", "technical_repository_catalogs", type_="check")
    op.create_check_constraint("ck_technical_catalog_size", "technical_repository_catalogs",
        "byte_length > 0 AND ((storage_kind = 'legacy' AND content IS NOT NULL "
        "AND byte_length = octet_length(content)) OR "
        "(storage_kind = 'git' AND content IS NULL))")


def downgrade() -> None:
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM technical_repository_snapshots WHERE content_storage = 'git')
           OR EXISTS (SELECT 1 FROM technical_repository_catalogs WHERE storage_kind = 'git') THEN
            RAISE EXCEPTION 'Git-backed Catalog bindings cannot be downgraded without loss';
        END IF;
    END $$""")
    op.drop_constraint("ck_technical_catalog_size", "technical_repository_catalogs", type_="check")
    op.create_check_constraint("ck_technical_catalog_size", "technical_repository_catalogs",
        "byte_length > 0 AND byte_length = octet_length(content)")
    op.alter_column("technical_repository_catalogs", "content", nullable=False)
    op.drop_column("technical_repository_catalogs", "storage_kind")
    op.drop_constraint("ck_technical_snapshot_storage", "technical_repository_snapshots",
                       type_="check")
    op.drop_column("technical_repository_snapshots", "content_storage")


