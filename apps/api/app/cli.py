# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import argparse
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert

from app.application.ai_governance_demo import seed_ai_governance_demo
from app.application.catalog_import import (
    CatalogImportMetadata,
    CatalogImportResult,
    CatalogImportService,
    CatalogImportValidationError,
)
from app.application.identity import IdentityService
from app.application.services import GrcService
from app.authentication.demo import (
    DEMO_ISSUER,
    DEMO_MEMBERSHIP_ID,
    DEMO_NAME,
    DEMO_SUBJECT,
    DEMO_TENANT_ID,
    DEMO_TENANT_NAME,
    DEMO_TENANT_SLUG,
    DEMO_USER_ID,
    demo_state_valid,
)
from app.config import get_settings
from app.domain.errors import EntityNotFoundError
from app.persistence.command_boundary import (
    CommandBoundary,
    CommandError,
    CommandLimits,
    run_command,
)
from app.persistence.database import (
    create_batch_command_boundary,
    create_session_factory,
    create_unit_of_work_factory,
    read_scope,
)
from app.persistence.identity import SQLIdentityRepository, SQLMembershipRepository
from app.persistence.models import TenantMembershipRecord, TenantRecord, UserIdentityRecord

logger = logging.getLogger(__name__)


def _default_ai_catalog_path() -> Path:
    bundled = Path("/opt/demo/nist-ai-rmf-gen-ai-1.0.0-catalog.json")
    if bundled.exists():
        return bundled
    return (
        Path(__file__).resolve().parents[3]
        / "examples"
        / "catalogs"
        / "nist-ai-rmf-gen-ai-1.0.0-catalog.json"
    )


def _default_ai_catalog_provenance_path() -> Path:
    bundled = Path("/opt/demo/nist-ai-rmf-gen-ai-1.0.0-catalog.provenance.json")
    if bundled.exists():
        return bundled
    return (
        Path(__file__).resolve().parents[3]
        / "examples"
        / "catalogs"
        / "nist-ai-rmf-gen-ai-1.0.0-catalog.provenance.json"
    )


def _default_eu_ai_act_catalog_path() -> Path:
    bundled = Path("/opt/demo/eu_ai_act_catalog.json")
    if bundled.exists():
        return bundled
    return Path(__file__).resolve().parents[3] / "examples" / "catalogs" / "eu_ai_act_catalog.json"


def _default_eu_nist_mapping_draft_path() -> Path:
    bundled = Path("/opt/demo/eu-ai-act_to_nist-genai_mapping-draft.json")
    if bundled.exists():
        return bundled
    return (
        Path(__file__).resolve().parents[3]
        / "examples"
        / "mappings"
        / "eu-ai-act_to_nist-genai_mapping-draft.json"
    )


def _run_batch_command[T](boundary: CommandBoundary, operation: Callable[[], T]) -> T:
    """Whole-command bounded retry of known deadlock/serialization rollbacks only."""
    return run_command(operation, limits=boundary.limits, name=boundary.operation)


def _bootstrap_demo() -> None:
    if get_settings().auth_mode != "demo":
        raise ValueError("bootstrap-demo requires AUTH_MODE=demo.")
    now = datetime.now(UTC)
    boundary = create_batch_command_boundary("cli.bootstrap_demo", create_session_factory())
    _run_batch_command(boundary, lambda: _bootstrap_demo_once(boundary, now))
    logger.info(
        "demo_workspace_bootstrapped tenant_id=%s user_identity_id=%s",
        DEMO_TENANT_ID,
        DEMO_USER_ID,
    )


def _bootstrap_demo_once(boundary: CommandBoundary, now: datetime) -> None:
    with boundary.transaction() as session:
        for model, values in (
            (TenantRecord, dict(id=DEMO_TENANT_ID, name=DEMO_TENANT_NAME, slug=DEMO_TENANT_SLUG)),
            (
                UserIdentityRecord,
                dict(
                    id=DEMO_USER_ID,
                    issuer=DEMO_ISSUER,
                    subject=DEMO_SUBJECT,
                    display_name=DEMO_NAME,
                    email=None,
                ),
            ),
            (
                TenantMembershipRecord,
                dict(
                    id=DEMO_MEMBERSHIP_ID,
                    tenant_id=DEMO_TENANT_ID,
                    user_id=DEMO_USER_ID,
                    role="catalog_editor",
                    status="active",
                ),
            ),
        ):
            session.execute(
                insert(model)
                .values(**values, created_at=now, updated_at=now)
                .on_conflict_do_nothing()
            )
            if model is not TenantMembershipRecord:
                # Check immediately so conflicting parent records cannot be referenced.
                if session.get(model, values["id"]) is None:
                    raise ValueError("Demo bootstrap conflicts with an existing record.")
        if not demo_state_valid(session):
            raise ValueError("Demo bootstrap conflicts with existing identity or authorization.")


def _bootstrap_tenant_admin(
    *,
    issuer: str,
    subject: str,
    tenant_id: UUID,
) -> tuple[UUID, UUID]:
    configured_issuer = get_settings().oidc_issuer_url
    if not configured_issuer or issuer != configured_issuer:
        raise ValueError("The issuer must exactly match the configured OIDC_ISSUER_URL.")
    if not subject or len(subject) > 255:
        raise ValueError("The external subject must be between 1 and 255 characters.")

    boundary = create_batch_command_boundary("cli.bootstrap_admin", create_session_factory())
    identity_id, membership_id = _run_batch_command(
        boundary,
        lambda: _bootstrap_tenant_admin_once(
            boundary, issuer=issuer, subject=subject, tenant_id=tenant_id
        ),
    )

    logger.info(
        "tenant_admin_membership_bootstrapped tenant_id=%s user_identity_id=%s membership_id=%s",
        tenant_id,
        identity_id,
        membership_id,
        extra={"audit_event": "tenant_admin_membership_bootstrapped"},
    )
    return identity_id, membership_id


def _bootstrap_tenant_admin_once(
    boundary: CommandBoundary, *, issuer: str, subject: str, tenant_id: UUID
) -> tuple[UUID, UUID]:
    with boundary.transaction() as session:
        if session.get(TenantRecord, tenant_id) is None:
            raise ValueError("The selected tenant does not exist.")
        identity = IdentityService(SQLIdentityRepository(session)).resolve_identity(
            issuer=issuer,
            subject=subject,
            display_name=None,
            email=None,
        )
        membership = SQLMembershipRepository(session).assign(
            tenant_id=tenant_id,
            user_id=identity.id,
            role="tenant_admin",
            status="active",
        )
    return identity.id, membership.id


def _create_tenant(*, name: str, slug: str) -> UUID:
    service = GrcService(create_unit_of_work_factory())
    limits = CommandLimits.batch(get_settings())
    return run_command(
        lambda: service.create_tenant(name, slug).id, limits=limits, name="cli.create_tenant"
    )


def _import_catalog(
    *,
    tenant_id: UUID,
    path: Path,
    metadata: CatalogImportMetadata,
    target_catalog_id: UUID | None,
) -> CatalogImportResult:
    # Operator-run local provisioning; uses the same validating service as any import.
    # The file is read once, before any gated transaction; every attempt reuses the bytes.
    content = path.read_bytes()
    service = CatalogImportService(
        create_unit_of_work_factory(),
        max_input_bytes=get_settings().catalog_import_max_input_bytes,
    )
    limits = CommandLimits.batch(get_settings())
    return run_command(
        lambda: service.import_catalog(
            tenant_id,
            content,
            metadata=metadata,
            target_catalog_id=target_catalog_id,
        ),
        limits=limits,
        name="cli.import_catalog",
    )


def _seed_ai_governance_demo(
    *,
    tenant_id: UUID,
    actor_id: UUID,
    catalog_path: Path,
    catalog_provenance_path: Path,
    eu_ai_act_catalog_path: Path,
    eu_ai_act_provenance_path: Path | None = None,
    mapping_draft_path: Path,
) -> str:
    result = seed_ai_governance_demo(
        session_factory=create_session_factory(),
        tenant_id=tenant_id,
        actor_id=actor_id,
        catalog_path=catalog_path,
        catalog_provenance_path=catalog_provenance_path,
        eu_ai_act_catalog_path=eu_ai_act_catalog_path,
        eu_ai_act_provenance_path=eu_ai_act_provenance_path,
        mapping_draft_path=mapping_draft_path,
    )
    outcome = "applied" if result.applied else "already applied"
    return (
        f"AI governance demo seed {outcome}. "
        f"Catalog {result.catalog_id}, revision {result.revision_id}."
    )


def _seed_ai_governance_demo_local(
    *,
    catalog_path: Path,
    catalog_provenance_path: Path,
    eu_ai_act_catalog_path: Path,
    eu_ai_act_provenance_path: Path | None = None,
    mapping_draft_path: Path,
) -> str:
    if get_settings().auth_mode != "demo":
        raise ValueError("seed-ai-governance-demo-local requires AUTH_MODE=demo.")
    with read_scope(create_session_factory())() as session:
        if not demo_state_valid(session):
            raise ValueError("Demo bootstrap conflicts with existing identity or authorization.")
    return _seed_ai_governance_demo(
        tenant_id=DEMO_TENANT_ID,
        actor_id=DEMO_USER_ID,
        catalog_path=catalog_path,
        catalog_provenance_path=catalog_provenance_path,
        eu_ai_act_catalog_path=eu_ai_act_catalog_path,
        eu_ai_act_provenance_path=eu_ai_act_provenance_path,
        mapping_draft_path=mapping_draft_path,
    )


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("bootstrap-demo", help="Provision the fixed local demo workspace.")
    bootstrap = commands.add_parser(
        "bootstrap-admin",
        help="Assign an OIDC identity the tenant-admin role for one existing tenant.",
    )
    bootstrap.add_argument("--issuer", required=True)
    bootstrap.add_argument("--subject", required=True)
    bootstrap.add_argument("--tenant-id", required=True, type=UUID)
    tenant = commands.add_parser("create-tenant", help="Create a tenant for local development.")
    tenant.add_argument("--name", required=True)
    tenant.add_argument("--slug", required=True)
    importer = commands.add_parser(
        "import-catalog",
        help=("Validate and import a supported OSCAL Catalog file (JSON or YAML) into a tenant."),
    )
    importer.add_argument("--tenant-id", required=True, type=UUID)
    importer.add_argument("--file", required=True, type=Path)
    importer.add_argument("--catalog-id", type=UUID, help="Add a revision to this catalog.")
    importer.add_argument("--catalog-name")
    importer.add_argument("--source-uri")
    importer.add_argument("--source-organization")
    importer.add_argument("--license-identifier")
    ai_demo = commands.add_parser(
        "seed-ai-governance-demo",
        help=(
            "Create the approved fictional AI governance demo dataset using "
            "existing authoring services."
        ),
    )
    ai_demo.add_argument("--tenant-id", required=True, type=UUID)
    ai_demo.add_argument("--actor-id", required=True, type=UUID)
    ai_demo.add_argument(
        "--catalog-file",
        type=Path,
        default=_default_ai_catalog_path(),
        help="Path to the approved upstream AI RMF catalog snapshot.",
    )
    ai_demo.add_argument(
        "--catalog-provenance-file",
        type=Path,
        default=_default_ai_catalog_provenance_path(),
        help="Path to the local provenance metadata for the bundled NIST GenAI snapshot.",
    )
    ai_demo.add_argument(
        "--eu-ai-act-catalog-file",
        type=Path,
        default=_default_eu_ai_act_catalog_path(),
        help="Path to the approved EU AI Act OSCAL catalog snapshot.",
    )
    ai_demo.add_argument(
        "--mapping-draft-file",
        type=Path,
        default=_default_eu_nist_mapping_draft_path(),
        help="Path to the EU AI Act to NIST GenAI draft mapping input.",
    )
    ai_demo_local = commands.add_parser(
        "seed-ai-governance-demo-local",
        help=(
            "Create the approved fictional AI governance demo dataset in local demo mode "
            "using the fixed demo tenant and actor."
        ),
    )
    ai_demo_local.add_argument(
        "--catalog-file",
        type=Path,
        default=_default_ai_catalog_path(),
        help="Path to the approved upstream AI RMF catalog snapshot.",
    )
    ai_demo_local.add_argument(
        "--catalog-provenance-file",
        type=Path,
        default=_default_ai_catalog_provenance_path(),
        help="Path to the local provenance metadata for the bundled NIST GenAI snapshot.",
    )
    ai_demo_local.add_argument(
        "--eu-ai-act-catalog-file",
        type=Path,
        default=_default_eu_ai_act_catalog_path(),
        help="Path to the approved EU AI Act OSCAL catalog snapshot.",
    )
    ai_demo_local.add_argument(
        "--mapping-draft-file",
        type=Path,
        default=_default_eu_nist_mapping_draft_path(),
        help="Path to the EU AI Act to NIST GenAI draft mapping input.",
    )
    for demo_parser in (ai_demo, ai_demo_local):
        demo_parser.add_argument(
            "--eu-ai-act-provenance-file",
            type=Path,
            help="EU catalog provenance (default: adjacent .provenance.json file).",
        )
    arguments = parser.parse_args()

    if arguments.command == "bootstrap-demo":
        try:
            _bootstrap_demo()
        except (ValueError, CommandError) as exc:
            parser.error(str(exc))
        print(f"Demo workspace {DEMO_TENANT_ID} is ready.")
    elif arguments.command == "bootstrap-admin":
        logging.basicConfig(level=logging.INFO, format="%(message)s")
        try:
            identity_id, membership_id = _bootstrap_tenant_admin(
                issuer=arguments.issuer,
                subject=arguments.subject,
                tenant_id=arguments.tenant_id,
            )
        except (ValueError, CommandError) as exc:
            parser.error(str(exc))
        print(f"Identity {identity_id} assigned tenant-admin membership {membership_id}.")
    elif arguments.command == "create-tenant":
        try:
            tenant_id = _create_tenant(name=arguments.name, slug=arguments.slug)
        except Exception as exc:  # noqa: BLE001 - report operator-facing failure
            parser.error(f"Tenant could not be created: {exc.__class__.__name__}")
        print(f"Tenant {tenant_id} created.")
    elif arguments.command == "import-catalog":
        try:
            result = _import_catalog(
                tenant_id=arguments.tenant_id,
                path=arguments.file,
                metadata=CatalogImportMetadata(
                    source_uri=arguments.source_uri,
                    source_organization=arguments.source_organization,
                    license_identifier=arguments.license_identifier,
                    catalog_name=arguments.catalog_name,
                ),
                target_catalog_id=arguments.catalog_id,
            )
        except CatalogImportValidationError as exc:
            for error in exc.result.errors:
                print(f"error: {error.code} {error.path or '-'}: {error.message}")
            parser.exit(1, "Catalog validation failed.\n")
        except (EntityNotFoundError, OSError, ValueError, CommandError) as exc:
            parser.error(str(exc))
        outcome = "created" if result.created else "already present"
        print(
            f"Catalog {result.catalog.id} revision {result.revision.id} "
            f"(#{result.revision.revision_number}, {result.control_count} controls) {outcome}."
        )
    elif arguments.command == "seed-ai-governance-demo":
        try:
            message = _seed_ai_governance_demo(
                tenant_id=arguments.tenant_id,
                actor_id=arguments.actor_id,
                catalog_path=arguments.catalog_file,
                catalog_provenance_path=arguments.catalog_provenance_file,
                eu_ai_act_catalog_path=arguments.eu_ai_act_catalog_file,
                eu_ai_act_provenance_path=arguments.eu_ai_act_provenance_file,
                mapping_draft_path=arguments.mapping_draft_file,
            )
        except (OSError, ValueError, EntityNotFoundError, RuntimeError, CommandError) as exc:
            parser.error(str(exc))
        print(message)
    elif arguments.command == "seed-ai-governance-demo-local":
        try:
            message = _seed_ai_governance_demo_local(
                catalog_path=arguments.catalog_file,
                catalog_provenance_path=arguments.catalog_provenance_file,
                eu_ai_act_catalog_path=arguments.eu_ai_act_catalog_file,
                eu_ai_act_provenance_path=arguments.eu_ai_act_provenance_file,
                mapping_draft_path=arguments.mapping_draft_file,
            )
        except (OSError, ValueError, EntityNotFoundError, RuntimeError, CommandError) as exc:
            parser.error(str(exc))
        print(message)


if __name__ == "__main__":
    main()
