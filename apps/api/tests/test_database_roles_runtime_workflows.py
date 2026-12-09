# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Workflows affected by the 29.1a column-level UPDATE allowlists, executed as runtime.

Every business call below runs on ``oscal_runtime`` connections (verified on connect and
checkout). Owner credentials are used only for tenant/membership fixtures and for
independent read-back of persisted state. Concurrency (ADR 0022) and publication
bookkeeping are asserted as part of each workflow.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.application.assessment_plans import AssessmentPlanService, StaleAssessmentPlanUpdate
from app.application.assessment_results import (
    AssessmentResultService,
    StaleAssessmentResultUpdate,
)
from app.application.component_definitions import (
    ComponentDefinitionService,
    StaleComponentDefinitionUpdate,
)
from app.application.implementations import ImplementationService, StaleImplementationUpdate
from app.application.mappings import MappingService, StaleMappingCollectionUpdate
from app.application.profiles import ProfileService, StaleProfileUpdate
from app.application.system_security_plans import (
    StaleInformationSystemUpdate,
    StaleSystemComponentUpdate,
    StaleSystemSecurityPlanUpdate,
    SystemSecurityPlanService,
)
from app.domain.implementations import (
    ImplementationInformation,
    ImplementationStatus,
    OscalImplementationStatus,
    Responsibility,
    ResponsibilityKind,
)
from app.persistence.database_roles import RUNTIME_ROLE
from tests.runtime_workflow import (
    RuntimeGraph,
    build_runtime_graph,
    component_inputs,
    mapping_pairs,
    plan_working_data,
    profile_imports,
    result_working_data,
)
from tests.test_assessment_results import _native_import_payload

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]


@pytest.fixture
def graph(
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    owner_cleanup,
) -> RuntimeGraph:
    return build_runtime_graph(runtime_session_factory, owner_session_factory)


def _owner_scalar(owner: sessionmaker[Session], sql: str, **params: object) -> object:
    with owner.begin() as session:
        return session.execute(text(sql), params).scalar_one()


def test_runtime_session_factory_executes_as_runtime(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    with runtime_session_factory.begin() as session:
        assert session.execute(text("SELECT current_user, session_user")).one() == (
            RUNTIME_ROLE,
            RUNTIME_ROLE,
        )


def test_runtime_profile_update_and_import_reordering(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    service = ProfileService(lambda: runtime_session_factory.begin())
    profile = service.get(graph.tenant_id, graph.ids["profile_id"])
    imports = profile_imports(graph, list(profile.imports))
    updated = service.update(
        graph.tenant_id, profile.id, profile.concurrency_version, "Renamed", None, "Two", imports
    )
    assert updated.concurrency_version == profile.concurrency_version + 1
    # Reorder (position UPDATE) and then remove (active UPDATE) the added import.
    reordered = service.update(
        graph.tenant_id,
        profile.id,
        updated.concurrency_version,
        "Renamed",
        None,
        "Reordered",
        list(reversed(updated.imports)),
    )
    reduced = service.update(
        graph.tenant_id,
        profile.id,
        reordered.concurrency_version,
        "Renamed",
        None,
        "One",
        [item for item in reordered.imports if item.id == profile.imports[0].id],
    )
    assert reduced.concurrency_version == profile.concurrency_version + 3
    with pytest.raises(StaleProfileUpdate):
        service.update(
            graph.tenant_id, profile.id, profile.concurrency_version, "Stale", None, "x", None
        )
    assert (
        _owner_scalar(
            owner_session_factory,
            "SELECT count(*) FILTER (WHERE active) || '/' || count(*) FROM profile_imports "
            "WHERE profile_id = :id",
            id=profile.id,
        )
        == "1/2"
    )


def test_runtime_mapping_collection_update_and_delete(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    service = MappingService(lambda: runtime_session_factory.begin())
    collection = service.get(graph.tenant_id, graph.ids["mapping_id"])
    updated = service.update(
        graph.tenant_id,
        collection.id,
        collection.concurrency_version,
        graph.actor,
        "Renamed mapping",
        "Updated",
        mapping_pairs(graph, justification="reviewed"),
    )
    assert updated.concurrency_version == collection.concurrency_version + 1
    with pytest.raises(StaleMappingCollectionUpdate):
        service.delete(
            graph.tenant_id, collection.id, expected_version=collection.concurrency_version
        )
    service.delete(graph.tenant_id, collection.id, expected_version=updated.concurrency_version)
    assert service.list(graph.tenant_id, limit=10, offset=0).total == 0


def test_runtime_component_definition_update_component_removal_and_delete(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    service = ComponentDefinitionService(lambda: runtime_session_factory.begin())
    definition = service.get(graph.tenant_id, graph.ids["definition_id"])
    control = (graph.ids["catalog_id"], graph.ids["revision_id"], graph.ids["control"])
    updated = service.update(
        graph.tenant_id,
        graph.actor_id,
        definition.id,
        definition.concurrency_version,
        "Renamed definition",
        component_inputs(definition, control),
    )
    assert len(updated.components) == 2
    removable = next(item for item in updated.components if item.id != definition.components[0].id)
    reduced = service.delete_component(
        graph.tenant_id,
        graph.actor_id,
        definition.id,
        removable.id,
        expected_version=updated.concurrency_version,
    )
    assert reduced is not None and len(reduced.components) == 1
    with pytest.raises(StaleComponentDefinitionUpdate):
        service.delete(graph.tenant_id, definition.id, expected_version=updated.concurrency_version)
    # The adopted snapshot is not involved: this definition was never adopted.
    service.delete(graph.tenant_id, definition.id, expected_version=reduced.concurrency_version)


def test_runtime_implementation_and_responsibility_updates(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    service = ImplementationService(lambda: runtime_session_factory.begin())
    implementation = service.get(graph.tenant_id, graph.ids["implementation_id"])
    updated = service.update(
        graph.tenant_id,
        graph.actor_id,
        implementation.id,
        expected_version=implementation.concurrency_version,
        information=ImplementationInformation(
            "Updated description.",
            ImplementationStatus.IMPLEMENTED,
            ["https://example.test/evidence"],
            [
                Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner"),
                Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team"),
            ],
            OscalImplementationStatus.PARTIAL,
            "Rollout in progress.",
        ),
    )
    assert updated.concurrency_version == implementation.concurrency_version + 1
    assert (
        _owner_scalar(
            owner_session_factory,
            "SELECT count(*) FROM implementation_responsibilities WHERE implementation_id = :id",
            id=implementation.id,
        )
        == 2
    )
    with pytest.raises(StaleImplementationUpdate):
        service.update(
            graph.tenant_id,
            graph.actor_id,
            implementation.id,
            expected_version=implementation.concurrency_version,
            information=ImplementationInformation(
                "Stale.", ImplementationStatus.IMPLEMENTED, [], [], None, None
            ),
        )


def test_runtime_system_component_and_ssp_updates(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    service = SystemSecurityPlanService(lambda: runtime_session_factory.begin())
    system = service.get_system(graph.tenant_id, graph.ids["system_id"])
    updated_system = service.update_system(
        graph.tenant_id,
        graph.actor_id,
        system["id"],
        expected_version=system["concurrency_version"],
        name="Renamed System",
        description="Updated.",
        system_boundary="Updated boundary.",
        system_ids=system["system_ids"],
        information_types=system["information_types"],
        operational_status="operational",
        status_remarks=None,
        security_sensitivity_level=None,
    )
    assert updated_system["concurrency_version"] == system["concurrency_version"] + 1
    with pytest.raises(StaleInformationSystemUpdate):
        service.update_system(
            graph.tenant_id,
            graph.actor_id,
            system["id"],
            expected_version=system["concurrency_version"],
            name="Stale",
            description=None,
            system_boundary=None,
            system_ids=system["system_ids"],
            information_types=system["information_types"],
            operational_status=None,
            status_remarks=None,
            security_sensitivity_level=None,
        )
    component = next(
        item
        for item in service.list_components(graph.tenant_id, system["id"])
        if item["id"] == graph.ids["component_id"]
    )
    component_update = {
        "title": "Renamed component",
        "description": "Updated.",
        "purpose": None,
        "status": "operational",
        "status_remarks": None,
    }
    updated_component = service.update_component(
        graph.tenant_id,
        graph.actor_id,
        system["id"],
        component["id"],
        expected_version=component["concurrency_version"],
        **component_update,
    )
    assert updated_component["concurrency_version"] == component["concurrency_version"] + 1
    with pytest.raises(StaleSystemComponentUpdate):
        service.update_component(
            graph.tenant_id,
            graph.actor_id,
            system["id"],
            component["id"],
            expected_version=component["concurrency_version"],
            **component_update,
        )
    plan = service.get_plan(graph.tenant_id, graph.ids["ssp_id"])
    updated_plan = service.update_plan(
        graph.tenant_id,
        graph.actor_id,
        plan["id"],
        expected_version=plan["concurrency_version"],
        title="Renamed SSP",
        control_implementation_description="Updated.",
    )
    assert updated_plan["concurrency_version"] == plan["concurrency_version"] + 1
    with pytest.raises(StaleSystemSecurityPlanUpdate):
        service.update_plan(
            graph.tenant_id,
            graph.actor_id,
            plan["id"],
            expected_version=plan["concurrency_version"],
            title="Stale",
            control_implementation_description=None,
        )


def test_runtime_ssp_association_attach_remove_and_publication(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    ssp = SystemSecurityPlanService(lambda: runtime_session_factory.begin())
    implementations = ImplementationService(lambda: runtime_session_factory.begin())
    second = implementations.create(
        graph.tenant_id,
        graph.actor_id,
        graph.ids["catalog_id"],
        graph.ids["revision_id"],
        graph.ids["control"],
        None,
        None,
        ImplementationInformation(
            "Second contribution.",
            ImplementationStatus.IN_PROGRESS,
            [],
            [],
            OscalImplementationStatus.IMPLEMENTED,
            None,
        ),
    )
    component = ssp.create_component(
        graph.tenant_id,
        graph.actor_id,
        graph.ids["system_id"],
        component_type="service",
        title="Second component",
        description="Second deployment.",
        purpose=None,
        status="operational",
        status_remarks=None,
    )
    plan = ssp.get_plan(graph.tenant_id, graph.ids["ssp_id"])
    # NULL -> value binding of system_id/system_component_id on the implementation.
    attached = ssp.associate_implementation(
        graph.tenant_id,
        graph.actor_id,
        plan["id"],
        second.id,
        component["id"],
        expected_version=plan["concurrency_version"],
        expected_implementation_version=second.concurrency_version,
    )
    bound = implementations.get(graph.tenant_id, second.id)
    assert (bound.system_id, bound.system_component_id) == (
        graph.ids["system_id"],
        component["id"],
    )
    validation = ssp.validate_plan(graph.tenant_id, plan["id"])
    assert validation["valid"], validation
    published = ssp.create_version(
        graph.tenant_id,
        graph.actor_id,
        plan["id"],
        expected_version=attached["concurrency_version"],
    )
    assert published["created"]
    with pytest.raises(StaleSystemSecurityPlanUpdate):
        ssp.remove_implementation(
            graph.tenant_id,
            graph.actor_id,
            plan["id"],
            second.id,
            expected_version=attached["concurrency_version"],
        )
    removed = ssp.remove_implementation(
        graph.tenant_id,
        graph.actor_id,
        plan["id"],
        second.id,
        expected_version=published["concurrency_version"],
    )
    republished = ssp.create_version(
        graph.tenant_id, graph.actor_id, plan["id"], expected_version=removed["concurrency_version"]
    )
    reused = ssp.create_version(
        graph.tenant_id,
        graph.actor_id,
        plan["id"],
        expected_version=republished["concurrency_version"],
    )
    assert republished["created"] and not reused["created"]
    assert reused["id"] == republished["id"]
    assert reused["concurrency_version"] == republished["concurrency_version"]
    assert len(ssp.list_versions(graph.tenant_id, plan["id"])) == 3


def test_runtime_assessment_plan_update_and_publication(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    service = AssessmentPlanService(lambda: runtime_session_factory.begin())
    plan = service.get_plan(graph.tenant_id, graph.ids["ap_id"])
    updated = service.update_plan(
        graph.tenant_id,
        graph.actor_id,
        plan["id"],
        expected_version=plan["concurrency_version"],
        title="Renamed AP",
        description="Updated.",
        working_data=plan_working_data(graph.ids["control"], graph.ids["subject_uuid"]),
    )
    assert updated["concurrency_version"] == plan["concurrency_version"] + 1
    with pytest.raises(StaleAssessmentPlanUpdate):
        service.create_version(
            graph.tenant_id,
            graph.actor_id,
            plan["id"],
            expected_version=plan["concurrency_version"],
        )
    version = service.create_version(
        graph.tenant_id, graph.actor_id, plan["id"], expected_version=updated["concurrency_version"]
    )
    reused = service.create_version(
        graph.tenant_id, graph.actor_id, plan["id"], expected_version=version["concurrency_version"]
    )
    assert version["created"] and not reused["created"] and reused["id"] == version["id"]
    assert service.export_version(graph.tenant_id, plan["id"], version["id"])


def test_runtime_assessment_result_update_import_and_publication(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    service = AssessmentResultService(lambda: runtime_session_factory.begin())
    result = service.get_result(graph.tenant_id, graph.ids["ar_id"])
    updated = service.update_result(
        graph.tenant_id,
        graph.actor_id,
        result["id"],
        expected_version=result["concurrency_version"],
        title="Runtime results",
        description="Updated.",
        working_data=result_working_data(graph.ids["control"], graph.ids["subject_uuid"]),
    )
    observation = updated["observations"][0]["id"]
    working = result_working_data(graph.ids["control"], graph.ids["subject_uuid"])
    working["observations"] = updated["observations"]
    working["findings"][0]["related_observation_ids"] = [str(observation)]
    linked = service.update_result(
        graph.tenant_id,
        graph.actor_id,
        result["id"],
        expected_version=updated["concurrency_version"],
        title="Runtime results",
        description="Updated.",
        working_data=working,
    )
    with pytest.raises(StaleAssessmentResultUpdate):
        service.update_result(
            graph.tenant_id,
            graph.actor_id,
            result["id"],
            expected_version=result["concurrency_version"],
            title="Stale",
            description=None,
            working_data=working,
        )
    assert service.validate_result(graph.tenant_id, result["id"])["valid"]
    version = service.create_version(
        graph.tenant_id,
        graph.actor_id,
        result["id"],
        expected_version=linked["concurrency_version"],
    )
    reused = service.create_version(
        graph.tenant_id,
        graph.actor_id,
        result["id"],
        expected_version=version["concurrency_version"],
    )
    assert version["created"] and not reused["created"] and reused["id"] == version["id"]

    payload = _native_import_payload(
        tenant_id=graph.tenant_id,
        plan_id=graph.ids["ap_id"],
        plan_version_id=graph.ids["ap_version_id"],
        control_id=graph.ids["control"],
        subject_uuid=UUID(graph.ids["subject_uuid"]),
    )
    imported, created = service.import_result(
        graph.tenant_id,
        graph.actor_id,
        assessment_plan_id=graph.ids["ap_id"],
        assessment_plan_version_id=graph.ids["ap_version_id"],
        document=payload,
    )
    replay, replay_created = service.import_result(
        graph.tenant_id,
        graph.actor_id,
        assessment_plan_id=graph.ids["ap_id"],
        assessment_plan_version_id=graph.ids["ap_version_id"],
        document=payload,
    )
    assert created and not replay_created and replay["id"] == imported["id"]
    imported_version = service.create_version(
        graph.tenant_id,
        graph.actor_id,
        imported["id"],
        expected_version=imported["concurrency_version"],
    )
    assert imported_version["created"]
    source = _owner_scalar(
        owner_session_factory,
        "SELECT source_provenance->>'submitted_by' FROM assessment_results WHERE id = :id",
        id=imported["id"],
    )
    assert source == str(graph.actor_id)
