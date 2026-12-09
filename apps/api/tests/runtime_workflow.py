# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Existing business workflows executed with the ``oscal_runtime`` credential (ADR 0029 §8).

Only tenant and membership creation (administrative in ADR 0029) use the owner session
factory. Every other operation runs through the unchanged application services on the
runtime session factory, whose connections are verified to be ``oscal_runtime``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.application.assessment_plans import AssessmentPlanService
from app.application.assessment_results import AssessmentResultService
from app.application.catalog_import import CatalogImportService
from app.application.component_definitions import (
    ComponentDefinitionService,
    ComponentInput,
    ComponentRequirementInput,
)
from app.application.implementations import ImplementationService
from app.application.mappings import MappingService
from app.application.profiles import ProfileService
from app.application.services import GrcService
from app.application.system_security_plans import SystemSecurityPlanService
from app.domain.catalogs.models import CatalogOriginType
from app.domain.identity.models import UserIdentity
from app.domain.implementations import (
    ImplementationInformation,
    ImplementationStatus,
    OscalImplementationStatus,
    Responsibility,
    ResponsibilityKind,
)
from app.domain.mappings import MappingEntrySpec, MappingPairSpec
from app.domain.profiles.models import ProfileImport
from app.persistence.database_roles import RUNTIME_ROLE
from app.persistence.identity import SQLIdentityRepository, SQLMembershipRepository
from app.persistence.models import CatalogControlIndexRecord
from app.persistence.repositories import SQLAlchemyUnitOfWork

TESTS = Path(__file__).parent
CATALOG_FIXTURE = TESTS / "fixtures" / "oscal_catalog.json"
EXAMPLES = TESTS.parents[2] / "examples" / "catalogs"


def grc(factory: sessionmaker[Session]) -> GrcService:
    return GrcService(lambda: SQLAlchemyUnitOfWork(factory))


def first_control(factory: sessionmaker[Session], tenant_id: UUID, revision_id: UUID) -> str:
    with factory.begin() as session:
        control = session.scalars(
            select(CatalogControlIndexRecord.oscal_control_id)
            .where(
                CatalogControlIndexRecord.tenant_id == tenant_id,
                CatalogControlIndexRecord.catalog_revision_id == revision_id,
            )
            .order_by(CatalogControlIndexRecord.oscal_control_id)
        ).first()
    assert control is not None
    return control


@dataclass
class RuntimeGraph:
    """Identifiers of one tenant's business graph created by the runtime credential."""

    tenant_id: UUID
    actor: UserIdentity
    ids: dict[str, Any] = field(default_factory=dict)

    @property
    def actor_id(self) -> UUID:
        return self.actor.id


def runtime_actor(
    runtime: sessionmaker[Session], owner: sessionmaker[Session], tenant_id: UUID
) -> UserIdentity:
    subject = f"runtime-role-{uuid4()}"
    with runtime.begin() as session:
        assert session.execute(text("SELECT current_user")).scalar_one() == RUNTIME_ROLE
        identity = SQLIdentityRepository(session).get_or_create(
            issuer="https://issuer.example.test",
            subject=subject,
            display_name="Runtime Author",
            email=None,
        )
    with owner.begin() as session:
        SQLMembershipRepository(session).assign(
            tenant_id=tenant_id, user_id=identity.id, role="catalog_editor", status="active"
        )
    return identity


def _information(description: str, responsibilities: list[Responsibility]) -> Any:
    return ImplementationInformation(
        description,
        ImplementationStatus.IN_PROGRESS,
        [],
        responsibilities,
        OscalImplementationStatus.IMPLEMENTED,
        None,
    )


def build_runtime_graph(
    runtime: sessionmaker[Session], owner: sessionmaker[Session]
) -> RuntimeGraph:
    """Create profile, mapping, component definition, implementation, System, SSP version,
    AP version and AR rows through the runtime credential."""
    tenant = grc(owner).create_tenant("Runtime tenant", f"rt-{uuid4().hex}")
    actor = runtime_actor(runtime, owner, tenant.id)
    graph = RuntimeGraph(tenant.id, actor)
    ids = graph.ids

    importer = CatalogImportService(lambda: SQLAlchemyUnitOfWork(runtime))
    source = importer.import_catalog(
        tenant.id, (EXAMPLES / "sample-security-practices.json").read_bytes()
    )
    target = importer.import_catalog(
        tenant.id, (EXAMPLES / "sample-data-handling.json").read_bytes()
    )
    ids["source"] = (
        source.catalog.id,
        source.revision.id,
        first_control(runtime, tenant.id, source.revision.id),
    )
    ids["target"] = (
        target.catalog.id,
        target.revision.id,
        first_control(runtime, tenant.id, target.revision.id),
    )

    catalog = grc(runtime).create_catalog(tenant.id, "Runtime baseline", CatalogOriginType.CUSTOM)
    revision = grc(runtime).create_draft_catalog_revision(
        tenant.id, catalog.id, json.loads(CATALOG_FIXTURE.read_text())
    )
    control = first_control(runtime, tenant.id, revision.id)
    ids.update(catalog_id=catalog.id, revision_id=revision.id, control=control)

    profile = ProfileService(lambda: runtime.begin()).create(
        tenant.id, source.catalog.id, source.revision.id, "Runtime profile", [ids["source"][2]]
    )
    ids["profile_id"] = profile.id
    collection = MappingService(lambda: runtime.begin()).create(
        tenant.id, actor, "Runtime mapping", "Initial", mapping_pairs(graph)
    )
    ids["mapping_id"] = collection.id

    definition = ComponentDefinitionService(lambda: runtime.begin()).create(
        tenant.id,
        actor.id,
        "Reusable identity measure",
        "service",
        "Reusable guidance.",
        [ComponentRequirementInput(catalog.id, revision.id, control, "Apply policy.")],
    )
    ids["definition_id"] = definition.id
    ids["definition_component_id"] = definition.components[0].id

    implementation = ImplementationService(lambda: runtime.begin()).create(
        tenant.id,
        actor.id,
        catalog.id,
        revision.id,
        control,
        None,
        None,
        _information(
            "The identity service enforces the approved policy.",
            [Responsibility(ResponsibilityKind.ACCOUNTABLE, actor.id, "Owner")],
        ),
    )
    ids["implementation_id"] = implementation.id

    ssp = SystemSecurityPlanService(lambda: runtime.begin())
    system = ssp.create_system(
        tenant.id,
        actor.id,
        name="Runtime Identity System",
        organization_id=None,
        description="Identity services.",
        system_boundary="The identity service.",
        system_ids=[{"id": "rt.example", "identifier_type": "https://example.test/id-types"}],
        information_types=[{"title": "Identity data", "description": "Authentication data."}],
        operational_status="operational",
        status_remarks=None,
        security_sensitivity_level=None,
    )
    component = ssp.create_component(
        tenant.id,
        actor.id,
        system["id"],
        component_type="service",
        title="Identity service",
        description="Production deployment.",
        purpose="Authenticate employees.",
        status="operational",
        status_remarks=None,
    )
    plan = ssp.create_plan(
        tenant.id,
        actor.id,
        system["id"],
        catalog_id=catalog.id,
        revision_id=revision.id,
        title="Runtime SSP",
        control_implementation_description="Included contributions.",
    )
    included = ssp.associate_implementation(
        tenant.id,
        actor.id,
        plan["id"],
        implementation.id,
        component["id"],
        expected_version=plan["concurrency_version"],
        expected_implementation_version=implementation.concurrency_version,
    )
    ssp_version = ssp.create_version(
        tenant.id, actor.id, plan["id"], expected_version=included["concurrency_version"]
    )
    assert ssp_version["created"]
    ids.update(
        system_id=system["id"],
        component_id=component["id"],
        subject_uuid=str(component["oscal_component_uuid"]),
        ssp_id=plan["id"],
        ssp_version_id=ssp_version["id"],
    )

    ap = AssessmentPlanService(lambda: runtime.begin())
    assessment_plan = ap.create_plan(
        tenant.id,
        actor.id,
        system["id"],
        ssp_version_id=ssp_version["id"],
        title="Runtime AP",
        description="Assess MFA coverage.",
    )
    ap.update_plan(
        tenant.id,
        actor.id,
        assessment_plan["id"],
        expected_version=ap.get_plan(tenant.id, assessment_plan["id"])["concurrency_version"],
        title="Runtime AP",
        description="Assess MFA coverage.",
        working_data=plan_working_data(control, ids["subject_uuid"]),
    )
    ap_version = ap.create_version(
        tenant.id,
        actor.id,
        assessment_plan["id"],
        expected_version=ap.get_plan(tenant.id, assessment_plan["id"])["concurrency_version"],
    )
    assert ap_version["created"]
    ids.update(ap_id=assessment_plan["id"], ap_version_id=ap_version["id"])

    result = AssessmentResultService(lambda: runtime.begin()).create_result(
        tenant.id,
        actor.id,
        system["id"],
        assessment_plan_id=assessment_plan["id"],
        assessment_plan_version_id=ap_version["id"],
        title="Runtime results",
        description="Execution outcome.",
    )
    ids["ar_id"] = result["id"]
    return graph


def mapping_pairs(graph: RuntimeGraph, justification: str = "coverage") -> list[MappingPairSpec]:
    source_catalog, source_revision, source_control = graph.ids["source"]
    target_catalog, target_revision, target_control = graph.ids["target"]
    return [
        MappingPairSpec(
            id=None,
            source_catalog_id=source_catalog,
            source_revision_id=source_revision,
            target_catalog_id=target_catalog,
            target_revision_id=target_revision,
            entries=(
                MappingEntrySpec(
                    id=None,
                    sources=(source_control,),
                    targets=(target_control,),
                    relationship="equivalent-to",
                    matching_rationale="semantic",
                    justification=justification,
                ),
            ),
        )
    ]


def profile_imports(graph: RuntimeGraph, existing: list[ProfileImport]) -> list[ProfileImport]:
    target_catalog, target_revision, target_control = graph.ids["target"]
    return [*existing, ProfileImport(uuid4(), target_catalog, target_revision, [target_control])]


def plan_working_data(control: str, subject_uuid: str) -> dict[str, Any]:
    return {
        "control_ids": [control],
        "source_objectives": [],
        "local_objectives": [
            {
                "objective_id": "local-mfa-objective",
                "control_id": control,
                "description": "Determine whether MFA is enforced for privileged access.",
                "methods": ["EXAMINE", "TEST"],
            }
        ],
        "subject_uuids": [subject_uuid],
        "activities": [],
        "tasks": [],
        "roles": [],
        "parties": [],
        "terms": None,
    }


def result_working_data(control: str, subject_uuid: str) -> dict[str, Any]:
    return {
        "reviewed_control_ids": [control],
        "start": "2026-11-20T00:00:00+00:00",
        "end": "2026-11-20T01:00:00+00:00",
        "observations": [
            {
                "title": "MFA challenge observed",
                "description": "MFA challenge is enforced for privileged login.",
                "methods": ["EXAMINE"],
                "collected_at": "2026-11-20T00:30:00+00:00",
                "subject_uuids": [subject_uuid],
                "evidence": [],
            }
        ],
        "findings": [
            {
                "title": "Objective coverage",
                "description": "Statement is implemented and evidenced.",
                "target_type": "objective-id",
                "target_id": "local-mfa-objective",
                "status": "satisfied",
                "related_observation_ids": [],
            }
        ],
    }


def component_inputs(definition: Any, control: tuple[UUID, UUID, str]) -> list[ComponentInput]:
    catalog_id, revision_id, control_id = control
    existing = definition.components[0]
    return [
        ComponentInput(
            existing.id,
            existing.type,
            existing.title,
            "Updated reusable guidance.",
            [ComponentRequirementInput(catalog_id, revision_id, control_id, "Apply policy.")],
        ),
        ComponentInput(
            None,
            "software",
            "Second reusable component",
            "Removable component.",
            [ComponentRequirementInput(catalog_id, revision_id, control_id, "Apply policy.")],
        ),
    ]
