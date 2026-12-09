# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import json
from pathlib import Path
from uuid import UUID

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Connection
from sqlalchemy.orm import sessionmaker

from app.application.catalog_import import CatalogImportMetadata, CatalogImportService
from app.authentication.demo import DEMO_TENANT_ID
from app.config import get_settings
from app.persistence.command_boundary import (
    CommandBoundary,
    CommandLimits,
    UnsupportedTransactionContext,
    connection_holds_installation_gate,
    run_command,
)
from app.persistence.models import CatalogRevisionRecord
from app.persistence.repositories import SQLAlchemyUnitOfWork

CATALOG_PATH = Path("/opt/demo/nist-sp-800-53-rev5.json")
CATALOG_UUID = UUID("ea7c7688-79c5-463b-a91b-0650f2d98623")
SEED_NAME = "nist-sp-800-53-rev5"
SOURCE_URI = "https://github.com/usnistgov/oscal-content/releases/tag/v1.5.0"


def seed_catalog(
    connection: Connection, catalog_path: Path, *, content: bytes | None = None
) -> bool:
    """Import the bundled catalog once, inside the caller's gated command transaction.

    Uses the shared installation gate (ADR 0029 §10); the former secondary seed key is gone.
    The caller must already hold the gate on ``connection`` (see :func:`main`); an ungated
    connection is rejected rather than gated late. ``content`` lets the caller read the file
    before the gated transaction starts.
    """
    if get_settings().auth_mode != "demo":
        raise RuntimeError("Demo catalog seeding requires AUTH_MODE=demo.")

    if not connection_holds_installation_gate(connection):
        raise UnsupportedTransactionContext(
            "The Compose catalog seed must run inside a gated command transaction."
        )
    # Schema creation by the seed is transitional and deferred to Package 2 (Compose jobs).
    connection.execute(
        text("CREATE TABLE IF NOT EXISTS compose_demo_seeds (name TEXT PRIMARY KEY)")
    )
    if connection.execute(
        text("SELECT 1 FROM compose_demo_seeds WHERE name = :name"), {"name": SEED_NAME}
    ).first():
        return False

    existing = connection.execute(
        select(CatalogRevisionRecord.id).where(
            CatalogRevisionRecord.tenant_id == DEMO_TENANT_ID,
            CatalogRevisionRecord.oscal_document_uuid == CATALOG_UUID,
        )
    ).first()
    if not existing:
        if content is None:
            content = catalog_path.read_bytes()
        if UUID(json.loads(content)["catalog"]["uuid"]) != CATALOG_UUID:
            raise ValueError("The bundled NIST catalog has an unexpected document UUID.")
        factory = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
        service = CatalogImportService(lambda: SQLAlchemyUnitOfWork(factory))
        service.import_catalog(
            DEMO_TENANT_ID,
            content,
            metadata=CatalogImportMetadata(
                source_uri=SOURCE_URI,
                source_organization="National Institute of Standards and Technology",
            ),
        )

    connection.execute(
        text("INSERT INTO compose_demo_seeds (name) VALUES (:name)"), {"name": SEED_NAME}
    )
    return not bool(existing)


def seed_once(boundary: CommandBoundary, content: bytes) -> bool:
    """One whole-command attempt: fresh session, bounded gate, seed, commit (or rollback)."""
    with boundary.transaction() as session:
        return seed_catalog(session.connection(), CATALOG_PATH, content=content)


def main() -> None:
    settings = get_settings()
    if settings.auth_mode != "demo":
        raise RuntimeError("Demo catalog seeding requires AUTH_MODE=demo.")
    # External I/O happens before the gated transaction; every attempt reuses these bytes.
    content = CATALOG_PATH.read_bytes()
    limits = CommandLimits.batch(settings)
    engine = create_engine(settings.get_database_url(), pool_pre_ping=True)
    try:
        boundary = CommandBoundary(
            sessionmaker(bind=engine, expire_on_commit=False),
            limits,
            operation="seed.compose_catalog",
        )
        created = run_command(
            lambda: seed_once(boundary, content), limits=limits, name="seed.compose_catalog"
        )
    finally:
        engine.dispose()
    print("Demo NIST catalog imported." if created else "Demo NIST catalog seed already applied.")


if __name__ == "__main__":
    main()
