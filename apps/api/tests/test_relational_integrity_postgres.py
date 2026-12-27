# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c2 PostgreSQL evidence: relational integrity of the SSP/AP/AR chain,
write-once implementation binding, assessment-type schema and AR import provenance.

Business operations and the structural INSERT/UPDATE probes run on ``oscal_runtime``
connections (the runtime holds table-wide INSERT on these tables and column-level UPDATE only
on the binding columns). Where runtime ACLs already deny an UPDATE, the database invariant
behind the ACL is demonstrated separately with the owner credential inside a transaction
that is always rolled back. Migration rehearsals run in isolated, rolled-back schemas.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from collaborative_oscal_oscal.catalog_index import canonical_json_sha256
from pydantic import ValidationError
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.api.assessment_plan_schemas import AssessmentPlanCreateInput
from app.application.assessment_plans import AssessmentPlanService
from app.application.assessment_results import (
    AssessmentResultImportConflict,
    AssessmentResultService,
)
from app.application.implementations import ImplementationService
from app.application.system_security_plans import (
    InvalidSystemSecurityPlan,
    SystemSecurityPlanService,
)
from app.domain.assessment_types import PRE_ACTIVATION_ASSESSMENT_TYPE, AssessmentType
from app.domain.implementations import (
    ImplementationInformation,
    ImplementationStatus,
    OscalImplementationStatus,
)
from app.persistence.database_roles import OWNER_ROLE, PROVISIONER_ROLE, RUNTIME_ROLE
from app.persistence.models import Base
from tests.runtime_workflow import (
    RuntimeGraph,
    build_runtime_graph,
    plan_working_data,
    result_working_data,
)
from tests.test_actor_identity_postgres import (
    _columns,
    _fingerprints,
    _isolated_schema,
    _populate_with_business_graph,
)
from tests.test_assessment_results import _native_import_payload

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

PREVIOUS_HEAD = "c8d1e4f7a2b9"
INTEGRITY_HEAD = "d9e2a6b4c1f8"
FK_VIOLATION = "23503"
CHECK_VIOLATION = "23514"
NOT_NULL_VIOLATION = "23502"
UNIQUE_VIOLATION = "23505"
INSUFFICIENT_PRIVILEGE = "42501"
BINDING_TRIGGER = "trg_implementation_binding_write_once"
ORIGIN_TRIGGER = "trg_assessment_result_origin_immutable"
DOCUMENT_TABLES = (
    "system_security_plan_versions",
    "assessment_plan_versions",
    "assessment_result_versions",
)


# --- Fixtures and helpers -----------------------------------------------------------------


@dataclass
class Chains:
    """Two independent chains (A, B) in one tenant plus an independent second tenant (X)."""

    graph: RuntimeGraph
    other: RuntimeGraph
    a: dict[str, Any] = field(default_factory=dict)
    b: dict[str, Any] = field(default_factory=dict)

    @property
    def tenant_id(self) -> UUID:
        return self.graph.tenant_id

    @property
    def actor_id(self) -> UUID:
        return self.graph.actor_id


def _information(description: str) -> ImplementationInformation:
    return ImplementationInformation(
        description,
        ImplementationStatus.IN_PROGRESS,
        [],
        [],
        OscalImplementationStatus.IMPLEMENTED,
        None,
    )


def _publish_result(factory: sessionmaker[Session], graph: RuntimeGraph, ids: dict) -> str:
    service = AssessmentResultService(lambda: factory.begin())
    result = service.get_result(graph.tenant_id, ids["ar_id"])
    working = result_working_data(ids["control"], ids["subject_uuid"])
    updated = service.update_result(
        graph.tenant_id,
        graph.actor_id,
        result["id"],
        expected_version=result["concurrency_version"],
        title=result["title"],
        description=result["description"],
        working_data=working,
    )
    working["observations"] = updated["observations"]
    working["findings"][0]["related_observation_ids"] = [str(updated["observations"][0]["id"])]
    linked = service.update_result(
        graph.tenant_id,
        graph.actor_id,
        result["id"],
        expected_version=updated["concurrency_version"],
        title=result["title"],
        description=result["description"],
        working_data=working,
    )
    version = service.create_version(
        graph.tenant_id,
        graph.actor_id,
        result["id"],
        expected_version=linked["concurrency_version"],
    )
    assert version["created"]
    return version["id"]


def _republish_ssp(factory: sessionmaker[Session], graph: RuntimeGraph, ssp_id: UUID) -> UUID:
    service = SystemSecurityPlanService(lambda: factory.begin())
    plan = service.get_plan(graph.tenant_id, ssp_id)
    updated = service.update_plan(
        graph.tenant_id,
        graph.actor_id,
        ssp_id,
        expected_version=plan["concurrency_version"],
        title=f"{plan['title']} (revised)",
        control_implementation_description="Revised contributions.",
    )
    version = service.create_version(
        graph.tenant_id, graph.actor_id, ssp_id, expected_version=updated["concurrency_version"]
    )
    assert version["created"]
    return version["id"]


def _republish_ap(
    factory: sessionmaker[Session], graph: RuntimeGraph, ids: dict[str, Any]
) -> dict[str, Any]:
    service = AssessmentPlanService(lambda: factory.begin())
    plan = service.get_plan(graph.tenant_id, ids["ap_id"])
    updated = service.update_plan(
        graph.tenant_id,
        graph.actor_id,
        ids["ap_id"],
        expected_version=plan["concurrency_version"],
        title=f"{plan['title']} (revised)",
        description="Revised scope.",
        working_data=plan_working_data(ids["control"], ids["subject_uuid"]),
    )
    version = service.create_version(
        graph.tenant_id,
        graph.actor_id,
        ids["ap_id"],
        expected_version=updated["concurrency_version"],
    )
    assert version["created"]
    return version


def _second_chain(factory: sessionmaker[Session], graph: RuntimeGraph) -> dict[str, Any]:
    """System B -> SSP B -> SSP version B1 -> AP B -> AP version B1 -> AR B in graph's tenant."""
    ids = graph.ids
    tenant, actor = graph.tenant_id, graph.actor_id
    implementation = ImplementationService(lambda: factory.begin()).create(
        tenant,
        actor,
        ids["catalog_id"],
        ids["revision_id"],
        ids["control"],
        None,
        None,
        _information("System B contribution."),
    )
    ssp = SystemSecurityPlanService(lambda: factory.begin())
    system = ssp.create_system(
        tenant,
        actor,
        name="System B",
        organization_id=None,
        description="Second System.",
        system_boundary="System B boundary.",
        system_ids=[{"id": "b.example", "identifier_type": "https://example.test/id-types"}],
        information_types=[{"title": "Data", "description": "Data."}],
        operational_status="operational",
        status_remarks=None,
        security_sensitivity_level=None,
    )
    component = ssp.create_component(
        tenant,
        actor,
        system["id"],
        component_type="service",
        title="Component B",
        description="Deployment B.",
        purpose=None,
        status="operational",
        status_remarks=None,
    )
    plan = ssp.create_plan(
        tenant,
        actor,
        system["id"],
        catalog_id=ids["catalog_id"],
        revision_id=ids["revision_id"],
        title="SSP B",
        control_implementation_description="B contributions.",
    )
    included = ssp.associate_implementation(
        tenant,
        actor,
        plan["id"],
        implementation.id,
        component["id"],
        expected_version=plan["concurrency_version"],
        expected_implementation_version=implementation.concurrency_version,
    )
    ssp_version = ssp.create_version(
        tenant, actor, plan["id"], expected_version=included["concurrency_version"]
    )
    subject_uuid = str(component["oscal_component_uuid"])
    ap = AssessmentPlanService(lambda: factory.begin())
    assessment_plan = ap.create_plan(
        tenant,
        actor,
        system["id"],
        ssp_version_id=ssp_version["id"],
        title="AP B",
        description="Assess B.",
    )
    ap.update_plan(
        tenant,
        actor,
        assessment_plan["id"],
        expected_version=assessment_plan["concurrency_version"],
        title="AP B",
        description="Assess B.",
        working_data=plan_working_data(ids["control"], subject_uuid),
    )
    ap_version = ap.create_version(
        tenant,
        actor,
        assessment_plan["id"],
        expected_version=ap.get_plan(tenant, assessment_plan["id"])["concurrency_version"],
    )
    result = AssessmentResultService(lambda: factory.begin()).create_result(
        tenant,
        actor,
        system["id"],
        assessment_plan_id=assessment_plan["id"],
        assessment_plan_version_id=ap_version["id"],
        title="AR B",
        description=None,
    )
    return {
        "system_id": system["id"],
        "component_id": component["id"],
        "implementation_id": implementation.id,
        "ssp_id": plan["id"],
        "ssp_version_id": ssp_version["id"],
        "ap_id": assessment_plan["id"],
        "ap_version_id": ap_version["id"],
        "ar_id": result["id"],
        "subject_uuid": subject_uuid,
    }


@pytest.fixture(scope="module")
def chains(runtime_engine: Engine, owner_engine: Engine) -> Chains:
    runtime = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    owner = sessionmaker(bind=owner_engine, expire_on_commit=False)
    graph = build_runtime_graph(runtime, owner)
    other = build_runtime_graph(runtime, owner)
    result = Chains(graph, other)
    ids = graph.ids
    result.a = {
        key: ids[key]
        for key in (
            "system_id",
            "component_id",
            "implementation_id",
            "ssp_id",
            "ssp_version_id",
            "ap_id",
            "ap_version_id",
            "ar_id",
        )
    }
    result.a["ar_version_id"] = _publish_result(runtime, graph, ids)
    # Later versions of the same parents; the AP stays pinned to SSP version A1 and the AR
    # to AP version A1.
    result.a["ssp_version_2_id"] = _republish_ssp(runtime, graph, ids["ssp_id"])
    result.a["ap_version_2_id"] = _republish_ap(runtime, graph, ids)["id"]
    result.b = _second_chain(runtime, graph)
    return result


@contextmanager
def _transaction(engine: Engine, role: str) -> Iterator[Connection]:
    """A connection whose transaction is always rolled back."""
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            assert connection.execute(text("SELECT current_user")).scalar_one() == role
            yield connection
        finally:
            transaction.rollback()


def _rejected(connection: Connection, sql: str, **params: object) -> tuple[str, str | None]:
    savepoint = connection.begin_nested()
    try:
        connection.execute(text(sql), params)
    except DBAPIError as error:
        savepoint.rollback()
        return error.orig.sqlstate, error.orig.diag.constraint_name  # type: ignore[union-attr]
    savepoint.rollback()
    pytest.fail(f"statement was accepted: {sql}")


def _accepted(connection: Connection, sql: str, **params: object) -> None:
    savepoint = connection.begin_nested()
    connection.execute(text(sql), params)
    savepoint.rollback()


def _digest() -> str:
    return uuid4().hex + uuid4().hex


INSERT_SSP_VERSION = (
    "INSERT INTO system_security_plan_versions (id, tenant_id, system_security_plan_id, "
    "catalog_id, revision_id, oscal_document_uuid, oscal_version, document_version, "
    "last_modified, content_sha256, document, diagnostics, created_at) SELECT "
    "gen_random_uuid(), :tenant_id, :ssp_id, :catalog_id, :revision_id, gen_random_uuid(), "
    "oscal_version, document_version, last_modified, :digest, document, diagnostics, "
    "created_at FROM system_security_plan_versions WHERE id = :template"
)
INSERT_AP = (
    "INSERT INTO assessment_plans (id, tenant_id, system_id, system_security_plan_id, "
    "system_security_plan_version_id, assessment_type, title, description, working_data, "
    "created_by, updated_by, created_at, updated_at, concurrency_version) SELECT "
    "gen_random_uuid(), :tenant_id, :system_id, :ssp_id, :ssp_version_id, :assessment_type, "
    "title, description, working_data, created_by, updated_by, created_at, updated_at, 1 "
    "FROM assessment_plans WHERE id = :template"
)
INSERT_AP_VERSION = (
    "INSERT INTO assessment_plan_versions (id, tenant_id, assessment_plan_id, "
    "system_security_plan_version_id, assessment_type, oscal_document_uuid, oscal_version, "
    "document_version, last_modified, content_sha256, document, diagnostics, created_at) "
    "SELECT gen_random_uuid(), :tenant_id, :ap_id, :ssp_version_id, :assessment_type, "
    "gen_random_uuid(), oscal_version, document_version, last_modified, :digest, document, "
    "diagnostics, created_at FROM assessment_plan_versions WHERE id = :template"
)
INSERT_AR = (
    "INSERT INTO assessment_results (id, tenant_id, system_id, assessment_plan_id, "
    "assessment_plan_version_id, title, description, working_data, created_by, updated_by, "
    "created_at, updated_at, concurrency_version) SELECT gen_random_uuid(), :tenant_id, "
    ":system_id, :ap_id, :ap_version_id, title, description, working_data, created_by, "
    "updated_by, created_at, updated_at, 1 FROM assessment_results WHERE id = :template"
)
INSERT_AR_VERSION = (
    "INSERT INTO assessment_result_versions (id, tenant_id, assessment_result_id, "
    "assessment_plan_version_id, oscal_document_uuid, oscal_version, document_version, "
    "last_modified, content_sha256, document, diagnostics, created_at) SELECT "
    "gen_random_uuid(), :tenant_id, :ar_id, :ap_version_id, gen_random_uuid(), oscal_version, "
    "document_version, last_modified, :digest, document, diagnostics, created_at "
    "FROM assessment_result_versions WHERE id = :template"
)


def _ssp_version_row(c: Chains, ssp: str, catalog: UUID, revision: UUID) -> tuple[str, dict]:
    params = {
        "tenant_id": c.tenant_id,
        "ssp_id": ssp,
        "catalog_id": catalog,
        "revision_id": revision,
        "digest": _digest(),
        "template": c.a["ssp_version_id"],
    }
    return INSERT_SSP_VERSION, params


def _ap_row(c: Chains, system: Any, ssp: Any, ssp_version: Any, kind: str) -> tuple[str, dict]:
    params = {
        "tenant_id": c.tenant_id,
        "system_id": system,
        "ssp_id": ssp,
        "ssp_version_id": ssp_version,
        "assessment_type": kind,
        "template": c.a["ap_id"],
    }
    return INSERT_AP, params


def _ap_version_row(c: Chains, ap: Any, ssp_version: Any, kind: str) -> tuple[str, dict]:
    params = {
        "tenant_id": c.tenant_id,
        "ap_id": ap,
        "ssp_version_id": ssp_version,
        "assessment_type": kind,
        "digest": _digest(),
        "template": c.a["ap_version_id"],
    }
    return INSERT_AP_VERSION, params


def _ar_row(c: Chains, system: Any, ap: Any, ap_version: Any) -> tuple[str, dict]:
    params = {
        "tenant_id": c.tenant_id,
        "system_id": system,
        "ap_id": ap,
        "ap_version_id": ap_version,
        "template": c.a["ar_id"],
    }
    return INSERT_AR, params


def _ar_version_row(c: Chains, ar: Any, ap_version: Any) -> tuple[str, dict]:
    params = {
        "tenant_id": c.tenant_id,
        "ar_id": ar,
        "ap_version_id": ap_version,
        "digest": _digest(),
        "template": c.a["ar_version_id"],
    }
    return INSERT_AR_VERSION, params


LEGACY = AssessmentType.LEGACY_UNCLASSIFIED.value


# --- A. Composite referential integrity ---------------------------------------------------


def test_valid_parallel_chains_are_persisted_and_accepted(
    chains: Chains, runtime_engine: Engine
) -> None:
    c, a, b = chains, chains.a, chains.b
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        for chain in (a, b):
            row = connection.execute(
                text(
                    "SELECT r.system_id = p.system_id AND p.system_id = s.system_id "
                    "AND v.assessment_plan_id = p.id "
                    "AND v.system_security_plan_version_id = p.system_security_plan_version_id "
                    "AND sv.system_security_plan_id = s.id "
                    "AND v.assessment_type = p.assessment_type "
                    "AND sv.catalog_id = s.catalog_id AND sv.revision_id = s.revision_id "
                    "FROM assessment_results r "
                    "JOIN assessment_plans p ON p.tenant_id = r.tenant_id "
                    "AND p.id = r.assessment_plan_id "
                    "JOIN assessment_plan_versions v ON v.tenant_id = r.tenant_id "
                    "AND v.id = r.assessment_plan_version_id "
                    "JOIN system_security_plans s ON s.tenant_id = p.tenant_id "
                    "AND s.id = p.system_security_plan_id "
                    "JOIN system_security_plan_versions sv ON sv.tenant_id = p.tenant_id "
                    "AND sv.id = p.system_security_plan_version_id WHERE r.id = :ar"
                ),
                {"ar": chain["ar_id"]},
            ).scalar_one()
            assert row is True
        catalog, revision = c.graph.ids["catalog_id"], c.graph.ids["revision_id"]
        for sql, params in (
            _ssp_version_row(c, a["ssp_id"], catalog, revision),
            _ap_row(c, a["system_id"], a["ssp_id"], a["ssp_version_id"], LEGACY),
            _ap_row(c, a["system_id"], a["ssp_id"], a["ssp_version_2_id"], LEGACY),
            _ap_row(c, b["system_id"], b["ssp_id"], b["ssp_version_id"], LEGACY),
            _ap_version_row(c, a["ap_id"], a["ssp_version_id"], LEGACY),
            _ar_row(c, a["system_id"], a["ap_id"], a["ap_version_2_id"]),
            _ar_row(c, b["system_id"], b["ap_id"], b["ap_version_id"]),
            _ar_version_row(c, a["ar_id"], a["ap_version_id"]),
        ):
            _accepted(connection, sql, **params)


CROSSED_CASES = {
    # §9.1 AP -> SSP / SSP version
    "ap_ssp_of_other_system": (
        lambda c: _ap_row(c, c.b["system_id"], c.a["ssp_id"], c.a["ssp_version_id"], LEGACY),
        "fk_assessment_plans_ssp_system",
    ),
    "ap_ssp_version_of_other_ssp": (
        lambda c: _ap_row(c, c.a["system_id"], c.a["ssp_id"], c.b["ssp_version_id"], LEGACY),
        "fk_assessment_plans_ssp_version_pin",
    ),
    # §9.1 SSP version baseline
    "ssp_version_with_other_baseline": (
        lambda c: _ssp_version_row(
            c, c.a["ssp_id"], c.graph.ids["source"][0], c.graph.ids["source"][1]
        ),
        "fk_system_security_plan_versions_plan_baseline",
    ),
    # §9.2 AP version -> AP (pin and type)
    "ap_version_with_other_version_of_same_ssp": (
        lambda c: _ap_version_row(c, c.a["ap_id"], c.a["ssp_version_2_id"], LEGACY),
        "fk_assessment_plan_versions_plan_pin",
    ),
    "ap_version_with_ssp_version_of_other_plan": (
        lambda c: _ap_version_row(c, c.a["ap_id"], c.b["ssp_version_id"], LEGACY),
        "fk_assessment_plan_versions_plan_pin",
    ),
    "ap_version_claiming_self_assessment_of_legacy_plan": (
        lambda c: _ap_version_row(
            c, c.a["ap_id"], c.a["ssp_version_id"], AssessmentType.SELF_ASSESSMENT.value
        ),
        "fk_assessment_plan_versions_plan_pin",
    ),
    "ap_version_claiming_independence_of_legacy_plan": (
        lambda c: _ap_version_row(
            c, c.a["ap_id"], c.a["ssp_version_id"], AssessmentType.INDEPENDENCE_CLAIMED.value
        ),
        "fk_assessment_plan_versions_plan_pin",
    ),
    # §9.3 AR -> AP / AP version
    "ar_plan_of_other_system": (
        lambda c: _ar_row(c, c.b["system_id"], c.a["ap_id"], c.a["ap_version_id"]),
        "fk_assessment_results_plan_system",
    ),
    "ar_version_of_other_plan": (
        lambda c: _ar_row(c, c.a["system_id"], c.a["ap_id"], c.b["ap_version_id"]),
        "fk_assessment_results_plan_version_pin",
    ),
    # §9.4 AR version -> AR
    "ar_version_with_other_version_of_same_plan": (
        lambda c: _ar_version_row(c, c.a["ar_id"], c.a["ap_version_2_id"]),
        "fk_assessment_result_versions_result_pin",
    ),
    "ar_version_with_version_of_other_plan": (
        lambda c: _ar_version_row(c, c.a["ar_id"], c.b["ap_version_id"]),
        "fk_assessment_result_versions_result_pin",
    ),
}


@pytest.mark.parametrize("case", sorted(CROSSED_CASES))
def test_same_tenant_crossed_reference_is_rejected_by_its_composite_key(
    case: str, chains: Chains, runtime_engine: Engine
) -> None:
    build, constraint = CROSSED_CASES[case]
    sql, params = build(chains)
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        assert _rejected(connection, sql, **params) == (FK_VIOLATION, constraint)


TENANT_QUALIFIED = {
    "fk_assessment_plans_system",
    "fk_assessment_plans_ssp",
    "fk_assessment_plans_ssp_version",
    "fk_assessment_plans_ssp_system",
    "fk_assessment_plans_ssp_version_pin",
    "fk_assessment_plan_versions_plan",
    "fk_assessment_plan_versions_plan_pin",
    "fk_assessment_plan_versions_ssp_version",
    "fk_assessment_results_system",
    "fk_assessment_results_plan",
    "fk_assessment_results_plan_version",
    "fk_assessment_results_plan_system",
    "fk_assessment_results_plan_version_pin",
    "fk_assessment_result_versions_result",
    "fk_assessment_result_versions_result_pin",
    "fk_assessment_result_versions_plan_version",
    "fk_system_security_plan_versions_plan",
    "fk_system_security_plan_versions_plan_baseline",
    "fk_system_security_plan_versions_baseline",
}


@pytest.mark.parametrize(
    "case", ["ssp_version", "ap", "ap_version", "ar", "ar_version", "ap_to_own_system"]
)
def test_cross_tenant_reference_is_rejected(
    case: str, chains: Chains, runtime_engine: Engine
) -> None:
    c, x = chains, chains.other.ids
    rows = {
        "ssp_version": lambda: _ssp_version_row(
            c, x["ssp_id"], c.graph.ids["catalog_id"], c.graph.ids["revision_id"]
        ),
        "ap": lambda: _ap_row(c, c.a["system_id"], x["ssp_id"], x["ssp_version_id"], LEGACY),
        "ap_version": lambda: _ap_version_row(c, x["ap_id"], x["ssp_version_id"], LEGACY),
        "ar": lambda: _ar_row(c, c.a["system_id"], x["ap_id"], x["ap_version_id"]),
        "ar_version": lambda: _ar_version_row(c, x["ar_id"], c.a["ap_version_id"]),
        # Tenant X System with tenant-A SSP chain, inserted under tenant X.
        "ap_to_own_system": lambda: (
            INSERT_AP,
            {
                **_ap_row(c, x["system_id"], c.a["ssp_id"], c.a["ssp_version_id"], LEGACY)[1],
                "tenant_id": c.other.tenant_id,
            },
        ),
    }
    sql, params = rows[case]()
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        state, constraint = _rejected(connection, sql, **params)
    assert state == FK_VIOLATION
    assert constraint in TENANT_QUALIFIED


@pytest.mark.parametrize(
    ("table", "assignment", "key", "expected"),
    [
        (
            "system_security_plans",
            "system_id = :b_system",
            "ssp_id",
            "trg_system_security_plan_context_immutable",
        ),
        (
            "system_security_plans",
            "catalog_id = :source_catalog, revision_id = :source_revision",
            "ssp_id",
            "trg_system_security_plan_context_immutable",
        ),
        (
            "assessment_plans",
            "system_security_plan_version_id = :a_ssp_version_2",
            "ap_id",
            None,  # pre-existing trg_assessment_plan_context_immutable (no constraint name)
        ),
        (
            "assessment_results",
            "assessment_plan_version_id = :a_ap_version_2",
            "ar_id",
            None,  # pre-existing trg_assessment_result_context_immutable
        ),
    ],
)
def test_parent_context_cannot_move_for_runtime_or_owner(
    table: str,
    assignment: str,
    key: str,
    expected: str | None,
    chains: Chains,
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    params = {
        "id": chains.a[key],
        "b_system": chains.b["system_id"],
        "source_catalog": chains.graph.ids["source"][0],
        "source_revision": chains.graph.ids["source"][1],
        "a_ssp_version_2": chains.a["ssp_version_2_id"],
        "a_ap_version_2": chains.a["ap_version_2_id"],
    }
    sql = f"UPDATE {table} SET {assignment} WHERE id = :id"  # noqa: S608
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        assert _rejected(connection, sql, **params)[0] == INSUFFICIENT_PRIVILEGE
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        state, constraint = _rejected(connection, sql, **params)
    assert state in {CHECK_VIOLATION, "P0001"}
    assert constraint == expected


def test_composite_keys_hold_even_without_context_triggers(
    chains: Chains, owner_engine: Engine
) -> None:
    """Isolated privileged integrity test: the FKs, not only the triggers, keep the pins."""
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        connection.exec_driver_sql(
            "ALTER TABLE assessment_plans DISABLE TRIGGER trg_assessment_plan_context_immutable"
        )
        connection.exec_driver_sql(
            "ALTER TABLE assessment_results DISABLE TRIGGER trg_assessment_result_context_immutable"
        )
        connection.exec_driver_sql(
            "ALTER TABLE system_security_plans "
            "DISABLE TRIGGER trg_system_security_plan_context_immutable"
        )
        cases = [
            (
                "UPDATE assessment_plans SET system_security_plan_version_id = :v WHERE id = :id",
                {"v": chains.b["ssp_version_id"], "id": chains.a["ap_id"]},
            ),
            (
                "UPDATE assessment_results SET assessment_plan_version_id = :v WHERE id = :id",
                {"v": chains.a["ap_version_2_id"], "id": chains.a["ar_id"]},
            ),
            (
                "UPDATE system_security_plans SET system_id = :v WHERE id = :id",
                {"v": chains.b["system_id"], "id": chains.a["ssp_id"]},
            ),
        ]
        for sql, params in cases:
            assert _rejected(connection, sql, **params)[0] == FK_VIOLATION


# --- B. Write-once implementation binding -------------------------------------------------


def _new_implementation(chains: Chains, factory: sessionmaker[Session]) -> UUID:
    return (
        ImplementationService(lambda: factory.begin())
        .create(
            chains.tenant_id,
            chains.actor_id,
            chains.graph.ids["catalog_id"],
            chains.graph.ids["revision_id"],
            chains.graph.ids["control"],
            None,
            None,
            _information("Binding probe."),
        )
        .id
    )


def _binding(owner_engine: Engine, implementation_id: UUID) -> tuple[Any, ...]:
    with owner_engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT system_id, system_component_id, concurrency_version, description "
                    "FROM control_implementations WHERE id = :id"
                ),
                {"id": implementation_id},
            ).one()
        )


def _bind(connection: Connection, implementation_id: UUID, **columns: object) -> None:
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    connection.execute(
        text(f"UPDATE control_implementations SET {assignments} WHERE id = :id"),  # noqa: S608
        {"id": implementation_id, **columns},
    )


def test_binding_transitions_null_to_value_once_per_column(
    chains: Chains,
    runtime_engine: Engine,
    owner_engine: Engine,
    runtime_session_factory: sessionmaker[Session],
) -> None:
    a, b = chains.a, chains.b
    implementation = _new_implementation(chains, runtime_session_factory)
    with runtime_engine.connect() as connection:
        with connection.begin():
            assert connection.execute(text("SELECT current_user")).scalar_one() == RUNTIME_ROLE
            _bind(connection, implementation, system_id=None)  # NULL -> NULL
            _bind(connection, implementation, system_id=a["system_id"])  # first System
        with connection.begin():
            _bind(connection, implementation, system_id=a["system_id"])  # A -> A
            _bind(connection, implementation, system_component_id=a["component_id"])
        with connection.begin():
            _bind(
                connection,
                implementation,
                system_id=a["system_id"],
                system_component_id=a["component_id"],
            )  # repeated assignment of the same values
    assert _binding(owner_engine, implementation)[:2] == (a["system_id"], a["component_id"])

    rejected = {
        "rebind_system": {"system_id": b["system_id"], "system_component_id": b["component_id"]},
        "rebind_system_only": {"system_id": b["system_id"]},
        "rebind_component": {"system_component_id": b["component_id"]},
        "clear_component": {"system_component_id": None},
        "clear_both": {"system_id": None, "system_component_id": None},
    }
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        for name, columns in rejected.items():
            assignments = ", ".join(f"{column} = :{column}" for column in columns)
            state, constraint = _rejected(
                connection,
                f"UPDATE control_implementations SET {assignments} WHERE id = :id",  # noqa: S608
                id=implementation,
                **columns,
            )
            assert (state, constraint) == (CHECK_VIOLATION, BINDING_TRIGGER), name
    # The owner cannot bypass the trigger either.
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        assert _rejected(
            connection,
            "UPDATE control_implementations SET system_id = :s WHERE id = :id",
            s=b["system_id"],
            id=implementation,
        ) == (CHECK_VIOLATION, BINDING_TRIGGER)


def test_component_completion_and_structural_binding_checks(
    chains: Chains,
    runtime_engine: Engine,
    owner_engine: Engine,
    runtime_session_factory: sessionmaker[Session],
) -> None:
    a, b = chains.a, chains.b
    implementation = _new_implementation(chains, runtime_session_factory)
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        # Component without System, component of another System, cross-tenant System.
        assert _rejected(
            connection,
            "UPDATE control_implementations SET system_component_id = :c WHERE id = :id",
            c=a["component_id"],
            id=implementation,
        ) == (CHECK_VIOLATION, "ck_implementation_component_requires_system")
        assert _rejected(
            connection,
            "UPDATE control_implementations SET system_id = :s, system_component_id = :c "
            "WHERE id = :id",
            s=a["system_id"],
            c=b["component_id"],
            id=implementation,
        ) == (FK_VIOLATION, "fk_implementations_system_component")
        assert _rejected(
            connection,
            "UPDATE control_implementations SET system_id = :s WHERE id = :id",
            s=chains.other.ids["system_id"],
            id=implementation,
        ) == (FK_VIOLATION, "fk_implementations_system")
        # Stable identity and tenant cannot move (ACL for runtime).
        assert (
            _rejected(
                connection,
                "UPDATE control_implementations SET tenant_id = :t WHERE id = :id",
                t=chains.other.tenant_id,
                id=implementation,
            )[0]
            == INSUFFICIENT_PRIVILEGE
        )
    assert _binding(owner_engine, implementation)[:2] == (None, None)


def test_rejected_rebinding_rolls_back_the_whole_mutation_and_keeps_the_token(
    chains: Chains,
    runtime_engine: Engine,
    owner_engine: Engine,
    runtime_session_factory: sessionmaker[Session],
) -> None:
    a, b = chains.a, chains.b
    implementation = _new_implementation(chains, runtime_session_factory)
    with runtime_engine.begin() as connection:
        _bind(connection, implementation, system_id=a["system_id"])
    before = _binding(owner_engine, implementation)
    with runtime_engine.connect() as connection:
        with pytest.raises(DBAPIError) as error:
            with connection.begin():
                connection.execute(
                    text(
                        "UPDATE control_implementations SET description = 'changed', "
                        "concurrency_version = concurrency_version + 1 WHERE id = :id"
                    ),
                    {"id": implementation},
                )
                _bind(connection, implementation, system_id=b["system_id"])
    assert error.value.orig.diag.constraint_name == BINDING_TRIGGER  # type: ignore[union-attr]
    assert _binding(owner_engine, implementation) == before


def test_ssp_detach_and_reattach_preserve_the_durable_binding(
    chains: Chains,
    owner_engine: Engine,
    runtime_session_factory: sessionmaker[Session],
) -> None:
    a, b = chains.a, chains.b
    tenant, actor = chains.tenant_id, chains.actor_id
    implementation = _new_implementation(chains, runtime_session_factory)
    ssp = SystemSecurityPlanService(lambda: runtime_session_factory.begin())
    implementations = ImplementationService(lambda: runtime_session_factory.begin())
    # A dedicated component: SSP A already holds a contribution for this control on A's
    # original component (one contribution per SSP/control/component).
    component = ssp.create_component(
        tenant,
        actor,
        a["system_id"],
        component_type="service",
        title=f"Detach probe {uuid4().hex[:8]}",
        description="Detach/reattach probe.",
        purpose=None,
        status="operational",
        status_remarks=None,
    )["id"]
    plan = ssp.get_plan(tenant, a["ssp_id"])
    attached = ssp.associate_implementation(
        tenant,
        actor,
        a["ssp_id"],
        implementation,
        component,
        expected_version=plan["concurrency_version"],
        expected_implementation_version=implementations.get(
            tenant, implementation
        ).concurrency_version,
    )
    bound = _binding(owner_engine, implementation)
    assert bound[:2] == (a["system_id"], component)

    detached = ssp.remove_implementation(
        tenant, actor, a["ssp_id"], implementation, expected_version=attached["concurrency_version"]
    )
    bound = _binding(owner_engine, implementation)
    assert bound[:2] == (a["system_id"], component)  # detach keeps the binding

    # Attaching to an SSP of another System is rejected (service and database agree).
    plan_b = ssp.get_plan(tenant, b["ssp_id"])
    with pytest.raises(InvalidSystemSecurityPlan) as rejected:
        ssp.associate_implementation(
            tenant,
            actor,
            b["ssp_id"],
            implementation,
            b["component_id"],
            expected_version=plan_b["concurrency_version"],
            expected_implementation_version=bound[2],
        )
    assert rejected.value.diagnostics[0]["code"] == "system_mismatch"
    assert _binding(owner_engine, implementation) == bound
    assert ssp.get_plan(tenant, b["ssp_id"])["concurrency_version"] == plan_b["concurrency_version"]

    reattached = ssp.associate_implementation(
        tenant,
        actor,
        a["ssp_id"],
        implementation,
        component,
        expected_version=detached["concurrency_version"],
        expected_implementation_version=bound[2],
    )
    assert reattached["concurrency_version"] > detached["concurrency_version"]
    assert _binding(owner_engine, implementation)[:2] == bound[:2]


# --- C. Assessment types ------------------------------------------------------------------


def test_assessment_type_schema_accepts_closed_values_and_rejects_others(
    chains: Chains, runtime_engine: Engine
) -> None:
    c, a = chains, chains.a
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        for kind in AssessmentType:
            sql, params = _ap_row(c, a["system_id"], a["ssp_id"], a["ssp_version_id"], kind.value)
            _accepted(connection, sql, **params)
        for table, row in (
            ("assessment_plans", _ap_row(c, a["system_id"], a["ssp_id"], a["ssp_version_id"], "x")),
            ("assessment_plan_versions", _ap_version_row(c, a["ap_id"], a["ssp_version_id"], "x")),
        ):
            sql, params = row
            for value, expected in (
                ("independent", (CHECK_VIOLATION, f"ck_{table}_assessment_type")),
                ("Self_Assessment", (CHECK_VIOLATION, f"ck_{table}_assessment_type")),
                (None, (NOT_NULL_VIOLATION, None)),
            ):
                assert _rejected(connection, sql, **{**params, "assessment_type": value}) == (
                    expected
                ), (table, value)
        # Omitting the column has no default to fall back to.
        state, _ = _rejected(
            connection,
            "INSERT INTO assessment_plans (id, tenant_id, system_id, system_security_plan_id, "
            "system_security_plan_version_id, title, working_data, created_by, updated_by, "
            "created_at, updated_at, concurrency_version) SELECT gen_random_uuid(), tenant_id, "
            "system_id, system_security_plan_id, system_security_plan_version_id, title, "
            "working_data, created_by, updated_by, created_at, updated_at, 1 "
            "FROM assessment_plans WHERE id = :id",
            id=a["ap_id"],
        )
        assert state == NOT_NULL_VIOLATION


def test_assessment_type_is_immutable_and_inherited(
    chains: Chains, runtime_engine: Engine, owner_engine: Engine
) -> None:
    a = chains.a
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        types = connection.execute(
            text(
                "SELECT p.assessment_type, array_agg(DISTINCT v.assessment_type), "
                "(SELECT pv.assessment_type FROM assessment_results r JOIN "
                "assessment_plan_versions pv ON pv.tenant_id = r.tenant_id "
                "AND pv.id = r.assessment_plan_version_id WHERE r.id = :ar) "
                "FROM assessment_plans p JOIN assessment_plan_versions v "
                "ON v.tenant_id = p.tenant_id AND v.assessment_plan_id = p.id "
                "WHERE p.id = :ap GROUP BY p.assessment_type"
            ),
            {"ap": a["ap_id"], "ar": a["ar_id"]},
        ).one()
        # Pre-activation writer: legacy, inherited by every version and derived by the AR.
        assert tuple(types) == (LEGACY, [LEGACY], LEGACY)
        for value in (
            AssessmentType.SELF_ASSESSMENT.value,
            AssessmentType.INDEPENDENCE_CLAIMED.value,
        ):
            assert (
                _rejected(
                    connection,
                    "UPDATE assessment_plans SET assessment_type = :v WHERE id = :id",
                    v=value,
                    id=a["ap_id"],
                )[0]
                == INSUFFICIENT_PRIVILEGE
            )
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        for value in (
            AssessmentType.SELF_ASSESSMENT.value,
            AssessmentType.INDEPENDENCE_CLAIMED.value,
        ):
            assert _rejected(
                connection,
                "UPDATE assessment_plans SET assessment_type = :v WHERE id = :id",
                v=value,
                id=a["ap_id"],
            ) == (CHECK_VIOLATION, "trg_assessment_plan_type_immutable")
        # Published versions remain immutable (pre-existing trigger, also for the new column).
        state, _ = _rejected(
            connection,
            "UPDATE assessment_plan_versions SET assessment_type = :v WHERE id = :id",
            v=AssessmentType.SELF_ASSESSMENT.value,
            id=a["ap_version_id"],
        )
        assert state != INSUFFICIENT_PRIVILEGE
        # Even with the type trigger disabled, the FK chain forbids an orphaned version type.
        connection.exec_driver_sql(
            "ALTER TABLE assessment_plans DISABLE TRIGGER trg_assessment_plan_type_immutable"
        )
        assert _rejected(
            connection,
            "UPDATE assessment_plans SET assessment_type = :v WHERE id = :id",
            v=AssessmentType.INDEPENDENCE_CLAIMED.value,
            id=a["ap_id"],
        ) == (FK_VIOLATION, "fk_assessment_plan_versions_plan_pin")


def test_additional_version_of_legacy_plan_stays_legacy_and_no_entry_point_selects_a_type(
    chains: Chains, runtime_session_factory: sessionmaker[Session], owner_engine: Engine
) -> None:
    graph = chains.graph
    version = _republish_ap(
        runtime_session_factory,
        graph,
        {**graph.ids, "ap_id": chains.b["ap_id"], "subject_uuid": chains.b["subject_uuid"]},
    )
    with owner_engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT assessment_type FROM assessment_plan_versions WHERE id = :id"),
                {"id": version["id"]},
            ).scalar_one()
            == LEGACY
        )
    assert PRE_ACTIVATION_ASSESSMENT_TYPE is AssessmentType.LEGACY_UNCLASSIFIED
    # REST: no type field (extra fields are rejected); the service signature has none either.
    with pytest.raises(ValidationError):
        AssessmentPlanCreateInput.model_validate(
            {
                "ssp_version_id": str(chains.a["ssp_version_id"]),
                "title": "Independent",
                "assessment_type": AssessmentType.INDEPENDENCE_CLAIMED.value,
            }
        )
    assert "assessment_type" not in inspect.signature(AssessmentPlanService.create_plan).parameters
    service = AssessmentPlanService(lambda: runtime_session_factory.begin())
    payload = service.get_plan(graph.tenant_id, chains.a["ap_id"])
    assert "assessment_type" not in payload


# --- D. AR import provenance --------------------------------------------------------------


def _import(chains: Chains, factory: sessionmaker[Session], **overrides: Any) -> tuple:
    ids = chains.graph.ids
    payload = _native_import_payload(
        tenant_id=chains.tenant_id,
        plan_id=ids["ap_id"],
        plan_version_id=ids["ap_version_id"],
        control_id=ids["control"],
        subject_uuid=UUID(ids["subject_uuid"]),
        **overrides,
    )
    service = AssessmentResultService(lambda: factory.begin())
    result, created = service.import_result(
        chains.tenant_id,
        chains.actor_id,
        assessment_plan_id=ids["ap_id"],
        assessment_plan_version_id=ids["ap_version_id"],
        document=payload,
    )
    return payload, result, created


def _origin(owner_engine: Engine, result_id: UUID) -> tuple[Any, ...]:
    with owner_engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT source_document_uuid, source_content_sha256, source_provenance, "
                    "created_by, created_at FROM assessment_results WHERE id = :id"
                ),
                {"id": result_id},
            ).one()
        )


def test_import_replay_conflict_and_original_submission_facts(
    chains: Chains, runtime_session_factory: sessionmaker[Session], owner_engine: Engine
) -> None:
    payload, imported, created = _import(chains, runtime_session_factory)
    assert created
    origin = _origin(owner_engine, imported["id"])
    assert origin[0] == UUID(payload["assessment-results"]["uuid"])
    assert len(origin[1]) == 64
    assert origin[2]["submitted_by"] == str(chains.actor_id) == str(origin[3])

    service = AssessmentResultService(lambda: runtime_session_factory.begin())
    replay, replay_created = service.import_result(
        chains.tenant_id,
        chains.actor_id,
        assessment_plan_id=chains.graph.ids["ap_id"],
        assessment_plan_version_id=chains.graph.ids["ap_version_id"],
        document=payload,
    )
    assert (replay["id"], replay_created) == (imported["id"], False)
    conflicting = json.loads(json.dumps(payload))
    conflicting["assessment-results"]["metadata"]["title"] = "Different content"
    with pytest.raises(AssessmentResultImportConflict):
        service.import_result(
            chains.tenant_id,
            chains.actor_id,
            assessment_plan_id=chains.graph.ids["ap_id"],
            assessment_plan_version_id=chains.graph.ids["ap_version_id"],
            document=conflicting,
        )
    # Publication (token bump) keeps the original provenance and submission facts.
    published = service.create_version(
        chains.tenant_id,
        chains.actor_id,
        imported["id"],
        expected_version=imported["concurrency_version"],
    )
    assert published["created"]
    assert published["concurrency_version"] == imported["concurrency_version"] + 1
    assert _origin(owner_engine, imported["id"]) == origin


def test_import_provenance_cannot_be_replaced_removed_partially_changed_or_added(
    chains: Chains,
    runtime_session_factory: sessionmaker[Session],
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    _, imported, _ = _import(chains, runtime_session_factory)
    origin = _origin(owner_engine, imported["id"])
    mutations = {
        "replace_source_uuid": "source_document_uuid = gen_random_uuid(), "
        "source_provenance = jsonb_set(source_provenance, '{source_document_uuid}', "
        "to_jsonb(gen_random_uuid()::text))",
        "replace_digest": f"source_content_sha256 = '{'0' * 64}'",
        "partial_submitter": "source_provenance = jsonb_set(source_provenance, "
        "'{submitted_by}', to_jsonb(gen_random_uuid()::text))",
        "partial_submitted_at": "source_provenance = source_provenance - 'submitted_at' "
        "|| jsonb_build_object('submitted_at', '2000-01-01T00:00:00+00:00')",
        "remove_all": "source_document_uuid = NULL, source_content_sha256 = NULL, "
        "source_provenance = NULL",
        "creator": "created_by = :other_actor",
    }
    params = {"id": imported["id"], "other_actor": chains.other.actor_id}
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        for name, assignment in mutations.items():
            sql = f"UPDATE assessment_results SET {assignment} WHERE id = :id"  # noqa: S608
            assert _rejected(connection, sql, **params)[0] == INSUFFICIENT_PRIVILEGE, name
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        for name, assignment in mutations.items():
            sql = f"UPDATE assessment_results SET {assignment} WHERE id = :id"  # noqa: S608
            assert _rejected(connection, sql, **params) == (CHECK_VIOLATION, ORIGIN_TRIGGER), name
        # A native AR cannot be converted into an imported AR.
        assert _rejected(
            connection,
            "UPDATE assessment_results SET source_document_uuid = gen_random_uuid(), "
            f"source_content_sha256 = '{'a' * 64}', source_provenance = '{{}}'::jsonb "
            "WHERE id = :id",
            id=chains.a["ar_id"],
        ) == (CHECK_VIOLATION, ORIGIN_TRIGGER)
    assert _origin(owner_engine, imported["id"]) == origin


def test_tenant_source_uuid_uniqueness_is_enforced_by_the_database(
    chains: Chains, runtime_session_factory: sessionmaker[Session], runtime_engine: Engine
) -> None:
    _, imported, _ = _import(chains, runtime_session_factory)
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        assert _rejected(
            connection,
            "INSERT INTO assessment_results (id, tenant_id, system_id, assessment_plan_id, "
            "assessment_plan_version_id, title, description, working_data, "
            "source_document_uuid, source_content_sha256, source_provenance, created_by, "
            "updated_by, created_at, updated_at, concurrency_version) SELECT "
            "gen_random_uuid(), tenant_id, system_id, assessment_plan_id, "
            "assessment_plan_version_id, title, description, working_data, "
            "source_document_uuid, source_content_sha256, source_provenance, created_by, "
            "updated_by, created_at, updated_at, 1 FROM assessment_results WHERE id = :id",
            id=imported["id"],
        ) == (UNIQUE_VIOLATION, "uq_assessment_results_source_document_uuid")


# --- E. Migration -------------------------------------------------------------------------

NEW_FOREIGN_KEYS = {
    "fk_system_security_plan_versions_plan_baseline": (
        "system_security_plan_versions",
        ["tenant_id", "system_security_plan_id", "catalog_id", "revision_id"],
        "system_security_plans",
        ["tenant_id", "id", "catalog_id", "revision_id"],
    ),
    "fk_assessment_plans_ssp_system": (
        "assessment_plans",
        ["tenant_id", "system_security_plan_id", "system_id"],
        "system_security_plans",
        ["tenant_id", "id", "system_id"],
    ),
    "fk_assessment_plans_ssp_version_pin": (
        "assessment_plans",
        ["tenant_id", "system_security_plan_version_id", "system_security_plan_id"],
        "system_security_plan_versions",
        ["tenant_id", "id", "system_security_plan_id"],
    ),
    "fk_assessment_plan_versions_plan_pin": (
        "assessment_plan_versions",
        ["tenant_id", "assessment_plan_id", "system_security_plan_version_id", "assessment_type"],
        "assessment_plans",
        ["tenant_id", "id", "system_security_plan_version_id", "assessment_type"],
    ),
    "fk_assessment_results_plan_system": (
        "assessment_results",
        ["tenant_id", "assessment_plan_id", "system_id"],
        "assessment_plans",
        ["tenant_id", "id", "system_id"],
    ),
    "fk_assessment_results_plan_version_pin": (
        "assessment_results",
        ["tenant_id", "assessment_plan_version_id", "assessment_plan_id"],
        "assessment_plan_versions",
        ["tenant_id", "id", "assessment_plan_id"],
    ),
    "fk_assessment_result_versions_result_pin": (
        "assessment_result_versions",
        ["tenant_id", "assessment_result_id", "assessment_plan_version_id"],
        "assessment_results",
        ["tenant_id", "id", "assessment_plan_version_id"],
    ),
}
NEW_FUNCTIONS = (
    "protect_implementation_binding",
    "protect_system_security_plan_context",
    "protect_assessment_plan_type",
    "protect_assessment_result_origin",
)


def test_database_and_orm_metadata_agree(owner_engine: Engine) -> None:
    with owner_engine.connect() as connection:
        for name, (table, columns, parent, parent_columns) in NEW_FOREIGN_KEYS.items():
            row = connection.execute(
                text(
                    "SELECT c.conrelid::regclass::text, c.confrelid::regclass::text, "
                    "ARRAY(SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(n, i) "
                    "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n "
                    "ORDER BY k.i), "
                    "ARRAY(SELECT a.attname::text FROM unnest(c.confkey) WITH ORDINALITY k(n, i) "
                    "JOIN pg_attribute a ON a.attrelid = c.confrelid AND a.attnum = k.n "
                    "ORDER BY k.i), c.confdeltype, c.confupdtype, c.confmatchtype, "
                    "c.condeferrable, c.convalidated "
                    "FROM pg_constraint c WHERE c.conname = :name AND c.contype = 'f'"
                ),
                {"name": name},
            ).one()
            assert tuple(row) == (
                table,
                parent,
                columns,
                parent_columns,
                "r",
                "a",
                "s",
                False,
                True,
            )
            orm = next(
                fk for fk in Base.metadata.tables[table].foreign_key_constraints if fk.name == name
            )
            assert list(orm.column_keys) == columns
            assert [element.column.name for element in orm.elements] == parent_columns
            assert orm.elements[0].column.table.name == parent
        for table in ("assessment_plans", "assessment_plan_versions"):
            nullable, default = connection.execute(
                text(
                    "SELECT a.attnotnull, pg_get_expr(d.adbin, d.adrelid) FROM pg_attribute a "
                    "LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum "
                    "WHERE a.attrelid = to_regclass(:table) AND a.attname = 'assessment_type'"
                ),
                {"table": f"public.{table}"},
            ).one()
            assert (nullable, default) == (True, None)
            column = Base.metadata.tables[table].c.assessment_type
            assert not column.nullable and column.server_default is None
        for name in NEW_FUNCTIONS:
            owner, definer, config, runtime_exec, provisioner_exec, public_exec = (
                connection.execute(
                    text(
                        "SELECT pg_get_userbyid(p.proowner), p.prosecdef, p.proconfig, "
                        "has_function_privilege(:runtime, p.oid, 'EXECUTE'), "
                        "has_function_privilege(:provisioner, p.oid, 'EXECUTE'), "
                        "EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, "
                        "acldefault('f', p.proowner))) e WHERE e.grantee = 0 "
                        "AND e.privilege_type = 'EXECUTE') "
                        "FROM pg_proc p WHERE p.oid = to_regprocedure(:sig)"
                    ),
                    {
                        "runtime": RUNTIME_ROLE,
                        "provisioner": PROVISIONER_ROLE,
                        "sig": f"public.{name}()",
                    },
                ).one()
            )
            assert owner == OWNER_ROLE
            assert definer is False
            assert config == ["search_path=pg_catalog, pg_temp"]
            assert (runtime_exec, provisioner_exec, public_exec) == (False, False, False)


# Retained (pre-29.1c2) FK -> composite FK that subsumes it (same child, same parent table).
RETAINED_FOREIGN_KEYS = {
    "fk_system_security_plan_versions_plan": "fk_system_security_plan_versions_plan_baseline",
    "fk_assessment_plans_ssp": "fk_assessment_plans_ssp_system",
    "fk_assessment_plans_ssp_version": "fk_assessment_plans_ssp_version_pin",
    "fk_assessment_plan_versions_plan": "fk_assessment_plan_versions_plan_pin",
    "fk_assessment_results_plan": "fk_assessment_results_plan_system",
    "fk_assessment_results_plan_version": "fk_assessment_results_plan_version_pin",
    "fk_assessment_result_versions_result": "fk_assessment_result_versions_result_pin",
}


def test_retained_single_column_keys_are_compatible_with_composite_keys(
    owner_engine: Engine,
) -> None:
    """The retained FKs are strictly weaker than the composites that subsume them: same
    child and parent table, column subset, NOT NULL columns, identical RESTRICT/NO ACTION
    actions, immediate. They can never accept what a composite rejects nor conflict on
    delete/update; they only duplicate a check."""
    query = text(
        "SELECT c.conrelid::regclass::text AS child, c.confrelid::regclass::text AS parent, "
        "ARRAY(SELECT a.attname::text FROM pg_attribute a WHERE a.attrelid = c.conrelid "
        "AND a.attnum = ANY (c.conkey)) AS columns, "
        "(SELECT bool_and(a.attnotnull) FROM pg_attribute a WHERE a.attrelid = c.conrelid "
        "AND a.attnum = ANY (c.conkey)) AS not_null, "
        "c.confdeltype, c.confupdtype, c.condeferrable "
        "FROM pg_constraint c WHERE c.conname = :name AND c.contype = 'f'"
    )
    with owner_engine.connect() as connection:
        for retained, composite in RETAINED_FOREIGN_KEYS.items():
            old = connection.execute(query, {"name": retained}).one()
            new = connection.execute(query, {"name": composite}).one()
            assert (old.child, old.parent) == (new.child, new.parent)
            assert set(old.columns) < set(new.columns)
            assert old.not_null and new.not_null
            assert (old.confdeltype, old.confupdtype, old.condeferrable) == ("r", "a", False)
            assert (new.confdeltype, new.confupdtype, new.condeferrable) == ("r", "a", False)


def _document_hashes(connection: Connection) -> dict[str, list[tuple[str, str, str]]]:
    return {
        table: [
            (str(row.id), row.content_sha256, canonical_json_sha256(row.document))
            for row in connection.execute(
                text(f"SELECT id, content_sha256, document FROM {table} ORDER BY id")  # noqa: S608
            )
        ]
        for table in DOCUMENT_TABLES
    }


def _populate(connection: Connection, monkeypatch: pytest.MonkeyPatch, config: Any) -> RuntimeGraph:
    # Populate with the current ORM at the current head, then return to the exact 29.1c2
    # schema (29.1c3 precedent of test_actor_identity_postgres.py). The downgraded schema is
    # identical to a fresh d9e2a6b4c1f8 installation (asserted by test_responsibility_
    # assignments_postgres.py::test_downgrade_reproduces_the_exact_29_1c2_schema), so the
    # upgrade paths exercised below remain the actual historical paths.
    command.upgrade(config, "head")
    graph = _populate_with_business_graph(connection, monkeypatch)
    joined = sessionmaker(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    graph.ids["ar_version_id"] = _publish_result(joined, graph, graph.ids)
    payload = _native_import_payload(
        tenant_id=graph.tenant_id,
        plan_id=graph.ids["ap_id"],
        plan_version_id=graph.ids["ap_version_id"],
        control_id=graph.ids["control"],
        subject_uuid=UUID(graph.ids["subject_uuid"]),
    )
    imported, _ = AssessmentResultService(lambda: joined.begin()).import_result(
        graph.tenant_id,
        graph.actor_id,
        assessment_plan_id=graph.ids["ap_id"],
        assessment_plan_version_id=graph.ids["ap_version_id"],
        document=payload,
    )
    graph.ids["imported_ar_id"] = imported["id"]
    second = SystemSecurityPlanService(lambda: joined.begin()).create_system(
        graph.tenant_id,
        graph.actor_id,
        name="Second System",
        organization_id=None,
        description="Second System.",
        system_boundary="Second boundary.",
        system_ids=[{"id": "second.example", "identifier_type": "https://example.test/id-types"}],
        information_types=[{"title": "Data", "description": "Data."}],
        operational_status="operational",
        status_remarks=None,
        security_sensitivity_level=None,
    )
    graph.ids["second_system_id"] = second["id"]
    command.downgrade(config, INTEGRITY_HEAD)
    return graph


def test_upgrade_of_populated_legacy_database_preserves_history_and_classifies_legacy(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, INTEGRITY_HEAD)
        graph = _populate(connection, monkeypatch, config)
        # Return to the actual previous head with the populated data: the legacy state.
        command.downgrade(config, PREVIOUS_HEAD)
        legacy_columns = _columns(connection, schema)
        assert "assessment_type" not in legacy_columns["assessment_plans"]
        before = _fingerprints(connection, schema, legacy_columns)
        documents_before = _document_hashes(connection)
        assert all(documents_before[table] for table in DOCUMENT_TABLES)

        command.upgrade(config, INTEGRITY_HEAD)

        assert _fingerprints(connection, schema, legacy_columns) == before
        assert _document_hashes(connection) == documents_before
        classified = connection.execute(
            text(
                "SELECT 'plan', assessment_type, count(*) FROM assessment_plans "
                "GROUP BY assessment_type UNION ALL SELECT 'version', assessment_type, "
                "count(*) FROM assessment_plan_versions GROUP BY assessment_type ORDER BY 1"
            )
        ).all()
        assert [tuple(row)[:2] for row in classified] == [("plan", LEGACY), ("version", LEGACY)]
        # Upgraded legacy data keeps working with the current writers.
        joined = sessionmaker(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )
        version = _republish_ap(joined, graph, graph.ids)
        assert version["created"]
        assert (
            connection.execute(
                text("SELECT assessment_type FROM assessment_plan_versions WHERE id = :id"),
                {"id": version["id"]},
            ).scalar_one()
            == LEGACY
        )


def test_clean_installation_reaches_head_with_the_new_objects(db_engine: Engine) -> None:
    with _isolated_schema(db_engine) as (connection, config, _schema):
        command.upgrade(config, "head")
        # The 29.1c2 objects persist at the current head (29.1c3 and 29.1c4a build on it).
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            ScriptDirectory.from_config(config).get_current_head()
        )
        names = set(
            connection.execute(
                text(
                    "SELECT conname FROM pg_constraint WHERE connamespace = "
                    "current_schema()::regnamespace"
                )
            ).scalars()
        )
        assert set(NEW_FOREIGN_KEYS) <= names
        triggers = set(
            connection.execute(
                text(
                    "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                    "WHERE c.relnamespace = current_schema()::regnamespace "
                    "AND NOT t.tgisinternal"
                )
            ).scalars()
        )
        assert {
            BINDING_TRIGGER,
            ORIGIN_TRIGGER,
            "trg_system_security_plan_context_immutable",
            "trg_assessment_plan_type_immutable",
        } <= triggers


def _disable(connection: Connection, table: str, trigger: str) -> None:
    connection.exec_driver_sql(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")


CORRUPTIONS: dict[str, Any] = {
    "ap_ssp_system": lambda connection, ids: (
        _disable(connection, "assessment_plans", "trg_assessment_plan_context_immutable"),
        connection.execute(
            text("UPDATE assessment_plans SET system_id = :s WHERE id = :id"),
            {"s": ids["second_system_id"], "id": ids["ap_id"]},
        ),
    ),
    "ssp_version_parent_baseline": lambda connection, ids: (
        _disable(
            connection,
            "system_security_plan_versions",
            "trg_system_security_plan_version_immutable",
        ),
        connection.execute(
            text(
                "UPDATE system_security_plan_versions SET catalog_id = :c, revision_id = :r "
                "WHERE id = :id"
            ),
            {"c": ids["source"][0], "r": ids["source"][1], "id": ids["ssp_version_id"]},
        ),
    ),
    "ap_version_plan_pin": lambda connection, ids: (
        connection.execute(
            text(
                "INSERT INTO system_security_plan_versions (id, tenant_id, "
                "system_security_plan_id, catalog_id, revision_id, oscal_document_uuid, "
                "oscal_version, document_version, last_modified, content_sha256, document, "
                "diagnostics, created_at) SELECT :new, tenant_id, system_security_plan_id, "
                "catalog_id, revision_id, gen_random_uuid(), oscal_version, document_version, "
                "last_modified, :digest, document, diagnostics, created_at "
                "FROM system_security_plan_versions WHERE id = :id"
            ),
            {"new": ids["spare_id"], "digest": _digest(), "id": ids["ssp_version_id"]},
        ),
        _disable(connection, "assessment_plan_versions", "trg_assessment_plan_version_immutable"),
        connection.execute(
            text(
                "UPDATE assessment_plan_versions SET system_security_plan_version_id = :v "
                "WHERE id = :id"
            ),
            {"v": ids["spare_id"], "id": ids["ap_version_id"]},
        ),
    ),
    "ar_version_result_pin": lambda connection, ids: (
        connection.execute(
            text(
                "INSERT INTO assessment_plan_versions (id, tenant_id, assessment_plan_id, "
                "system_security_plan_version_id, oscal_document_uuid, oscal_version, "
                "document_version, last_modified, content_sha256, document, diagnostics, "
                "created_at) SELECT :new, tenant_id, assessment_plan_id, "
                "system_security_plan_version_id, gen_random_uuid(), oscal_version, "
                "document_version, last_modified, :digest, document, diagnostics, created_at "
                "FROM assessment_plan_versions WHERE id = :id"
            ),
            {"new": ids["spare_id"], "digest": _digest(), "id": ids["ap_version_id"]},
        ),
        _disable(
            connection, "assessment_result_versions", "trg_assessment_result_version_immutable"
        ),
        connection.execute(
            text(
                "UPDATE assessment_result_versions SET assessment_plan_version_id = :v "
                "WHERE id = :id"
            ),
            {"v": ids["spare_id"], "id": ids["ar_version_id"]},
        ),
    ),
    # Incomplete provenance can only exist if the ADR 0023 completeness CHECK is missing:
    # reported both as a schema finding and as a data finding.
    "ar_import_provenance": lambda connection, ids: (
        connection.exec_driver_sql(
            "ALTER TABLE assessment_results "
            "DROP CONSTRAINT ck_assessment_results_source_import_completeness"
        ),
        connection.execute(
            text("UPDATE assessment_results SET source_provenance = NULL WHERE id = :id"),
            {"id": ids["imported_ar_id"]},
        ),
    ),
    "[schema]": lambda connection, ids: connection.exec_driver_sql(
        "ALTER TABLE assessment_plan_versions DROP CONSTRAINT "
        "uq_assessment_plan_versions_identity CASCADE"
    ),
}


@pytest.mark.parametrize("finding", sorted(CORRUPTIONS))
def test_preflight_fails_closed_without_repair_or_partial_effects(
    finding: str, db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, INTEGRITY_HEAD)
        graph = _populate(connection, monkeypatch, config)
        command.downgrade(config, PREVIOUS_HEAD)
        CORRUPTIONS[finding](connection, {**graph.ids, "spare_id": uuid4()})
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)
        documents_before = _document_hashes(connection)
        with pytest.raises(Exception, match="Relational integrity preflight failed") as error:
            command.upgrade(config, INTEGRITY_HEAD)
        assert finding in str(error.value)
        assert "nothing was changed" in str(error.value)
        # Only record IDs are reported, never document content.
        assert '"assessment-' not in str(error.value)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            PREVIOUS_HEAD
        )
        assert _columns(connection, schema) == columns
        assert _fingerprints(connection, schema, columns) == before
        assert _document_hashes(connection) == documents_before


def test_preflight_accepts_historical_provenance_valid_under_adr_0023(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR 0023 persists only completeness and digest format. Provenance JSON that differs
    from today's writer (other submitter than creator, missing or extra keys, non-object)
    was valid under ADR 0023 and must upgrade unchanged — no new invariant, no repair."""
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, INTEGRITY_HEAD)
        graph = _populate(connection, monkeypatch, config)
        command.downgrade(config, PREVIOUS_HEAD)
        variants = [
            "jsonb_set(source_provenance, '{submitted_by}', to_jsonb(gen_random_uuid()::text))",
            "source_provenance - 'submitted_at' - 'source_document_uuid'",
            "'[\"legacy\"]'::jsonb",
        ]
        imported = []
        for variant in variants:
            # Historical imported AR (owner fixture at the previous head): copy of the
            # imported AR with a new source UUID and a provenance shape valid under ADR 0023.
            row_id = uuid4()
            connection.execute(
                text(
                    "INSERT INTO assessment_results (id, tenant_id, system_id, "
                    "assessment_plan_id, assessment_plan_version_id, title, description, "
                    "working_data, source_document_uuid, source_content_sha256, "
                    "source_provenance, created_by, updated_by, created_at, updated_at, "
                    "concurrency_version) SELECT :new, tenant_id, system_id, "
                    "assessment_plan_id, assessment_plan_version_id, title, description, "
                    "working_data, gen_random_uuid(), source_content_sha256, "
                    f"{variant}, created_by, updated_by, created_at, updated_at, 1 "  # noqa: S608
                    "FROM assessment_results WHERE id = :id"
                ),
                {"new": row_id, "id": graph.ids["imported_ar_id"]},
            )
            imported.append(row_id)
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)

        command.upgrade(config, INTEGRITY_HEAD)

        assert _fingerprints(connection, schema, columns) == before
        mismatched = connection.execute(
            text(
                "SELECT count(*) FROM assessment_results WHERE id = ANY(:ids) "
                "AND source_provenance ->> 'submitted_by' IS DISTINCT FROM created_by::text"
            ),
            {"ids": imported},
        ).scalar_one()
        # Rows are preserved unchanged (fingerprints); the submitter-differs and non-object
        # variants are still present after the upgrade.
        assert mismatched == 2


# Catalog snapshot of one schema, with the schema name normalized away.
_CATALOG_QUERIES = {
    "columns": (
        "SELECT table_name || '.' || column_name || ' ' || data_type || ' ' || is_nullable "
        "|| ' ' || coalesce(column_default, '') FROM information_schema.columns "
        "WHERE table_schema = :schema"
    ),
    "constraints": (
        "SELECT conrelid::regclass::text || ' ' || conname || ' ' || "
        "pg_get_constraintdef(oid) FROM pg_constraint "
        "WHERE connamespace = to_regnamespace(:schema)"
    ),
    "indexes": "SELECT indexdef FROM pg_indexes WHERE schemaname = :schema",
    "triggers": (
        "SELECT pg_get_triggerdef(t.oid) FROM pg_trigger t JOIN pg_class c "
        "ON c.oid = t.tgrelid WHERE c.relnamespace = to_regnamespace(:schema) "
        "AND NOT t.tgisinternal"
    ),
    "functions": (
        "SELECT pg_get_functiondef(p.oid) FROM pg_proc p "
        "WHERE p.pronamespace = to_regnamespace(:schema)"
    ),
}


def _catalog(connection: Connection, schema: str) -> dict[str, list[str]]:
    return {
        name: sorted(
            value.replace(f'"{schema}".', "").replace(f"{schema}.", "")
            for value in connection.execute(text(query), {"schema": schema}).scalars()
        )
        for name, query in _CATALOG_QUERIES.items()
    }


@pytest.mark.parametrize("historical_head", [PREVIOUS_HEAD, "b7e3d9a1c5f2"])
def test_downgrade_reproduces_the_exact_historical_schema(
    historical_head: str, db_engine: Engine
) -> None:
    """Migration rehearsals that populate at head and downgrade (this module and
    test_actor_identity_postgres.py) start from a schema identical to a fresh historical
    installation, so they exercise the actual historical upgrade path."""
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, historical_head)
        fresh = _catalog(connection, schema)
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, "head")
        command.downgrade(config, historical_head)
        downgraded = _catalog(connection, schema)
    assert all(fresh.values())
    assert downgraded == fresh


def test_downgrade_refuses_to_discard_non_legacy_classification(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, INTEGRITY_HEAD)
        graph = _populate(connection, monkeypatch, config)
        connection.execute(
            text(INSERT_AP),
            {
                "tenant_id": graph.tenant_id,
                "system_id": graph.ids["system_id"],
                "ssp_id": graph.ids["ssp_id"],
                "ssp_version_id": graph.ids["ssp_version_id"],
                "assessment_type": AssessmentType.SELF_ASSESSMENT.value,
                "template": graph.ids["ap_id"],
            },
        )
        with pytest.raises(Exception, match="Refusing to drop assessment classification"):
            command.downgrade(config, PREVIOUS_HEAD)
        assert "assessment_type" in _columns(connection, schema)["assessment_plans"]
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            INTEGRITY_HEAD
        )


# --- F. OSCAL interoperability ------------------------------------------------------------


def test_exports_are_the_unchanged_stored_documents_without_new_properties(
    chains: Chains, runtime_session_factory: sessionmaker[Session], owner_engine: Engine
) -> None:
    tenant, a = chains.tenant_id, chains.a
    ssp = SystemSecurityPlanService(lambda: runtime_session_factory.begin())
    ap = AssessmentPlanService(lambda: runtime_session_factory.begin())
    ar = AssessmentResultService(lambda: runtime_session_factory.begin())
    exports = {
        "system_security_plan_versions": (
            a["ssp_version_id"],
            ssp.export_version(tenant, a["ssp_id"], a["ssp_version_id"]),
        ),
        "assessment_plan_versions": (
            a["ap_version_id"],
            ap.export_version(tenant, a["ap_id"], a["ap_version_id"]),
        ),
        "assessment_result_versions": (
            a["ar_version_id"],
            ar.export_version(tenant, a["ar_id"], a["ar_version_id"]),
        ),
    }
    with owner_engine.connect() as connection:
        for table, (version_id, exported) in exports.items():
            stored = connection.execute(
                text(f"SELECT document FROM {table} WHERE id = :id"),  # noqa: S608
                {"id": version_id},
            ).scalar_one()
            assert canonical_json_sha256(exported) == canonical_json_sha256(stored), table
            serialized = json.dumps(exported)
            assert "assessment-type" not in serialized and "assessment_type" not in serialized
    ssp_document = exports["system_security_plan_versions"][1]["system-security-plan"]
    assert "import-profile" in ssp_document
    plan_document = exports["assessment_plan_versions"][1]["assessment-plan"]
    assert plan_document["import-ssp"]["href"].endswith(f"/{a['ssp_version_id']}/export")
    result_document = exports["assessment_result_versions"][1]["assessment-results"]
    assert result_document["import-ap"]["href"].endswith(f"/{a['ap_version_id']}/export")
