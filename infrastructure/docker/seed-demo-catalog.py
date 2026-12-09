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
    CommandLimits,
    acquire_installation_gate,
    configure_command_transaction,
)
from app.persistence.models import CatalogRevisionRecord
from app.persistence.repositories import SQLAlchemyUnitOfWork

CATALOG_PATH = Path("/opt/demo/nist-sp-800-53-rev5.json")
CATALOG_UUID = UUID("ea7c7688-79c5-463b-a91b-0650f2d98623")
SEED_NAME = "nist-sp-800-53-rev5"
SOURCE_URI = "https://github.com/usnistgov/oscal-content/releases/tag/v1.5.0"


def seed_catalog(connection: Connection, catalog_path: Path) -> bool:
    """Import the bundled catalog once, inside the caller's gated transaction.

    Uses the shared installation gate (ADR 0029 10); the former secondary seed key is gone.
    Taking the gate here is a no-op wait when the transaction owner already holds it (the
    advisory lock is re-entrant for the owning backend).
    """
    if get_settings().auth_mode != "demo":
        raise RuntimeError("Demo catalog seeding requires AUTH_MODE=demo.")

    acquire_installation_gate(connection, operation="seed.compose_catalog")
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


def main() -> None:
    settings = get_settings()
    limits = CommandLimits.batch(settings)
    engine = create_engine(settings.get_database_url(), pool_pre_ping=True)
    try:
        with engine.connect().execution_options(isolation_level="READ COMMITTED") as connection:
            with connection.begin():
                configure_command_transaction(connection, limits)
                acquire_installation_gate(connection, limits, operation="seed.compose_catalog")
                created = seed_catalog(connection, CATALOG_PATH)
    finally:
        engine.dispose()
    print("Demo NIST catalog imported." if created else "Demo NIST catalog seed already applied.")


if __name__ == "__main__":
    main()
