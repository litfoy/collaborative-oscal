# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1b evidence: installation gate and command transaction boundary.

Every business operation runs on ``oscal_runtime`` connections (verified on connect and
checkout). The owner credential is used only for tenant/membership fixtures, independent
read-back and the transitional Compose seed (deferred to Package 2). Each test uses
independent connections, deterministic synchronization (events, ``pg_locks`` polling) and
bounded waits.
"""

from __future__ import annotations

import importlib.util
import inspect
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Engine, event, select, text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.api import commands
from app.application.ai_governance_demo import seed_ai_governance_demo
from app.application.assessment_plans import AssessmentPlanService
from app.application.assessment_results import AssessmentResultService
from app.application.catalog_import import CatalogImportService
from app.application.compliance_explorer import ComplianceExplorerService
from app.application.component_definitions import ComponentDefinitionService
from app.application.implementations import ImplementationService, StaleImplementationUpdate
from app.application.mappings import MappingService
from app.application.profiles import ProfileService, StaleProfileUpdate
from app.application.services import GrcService
from app.application.system_security_plans import (
    InvalidSystemSecurityPlan,
    StaleSystemSecurityPlanUpdate,
    SystemSecurityPlanService,
)
from app.domain.catalogs.models import CatalogOriginType
from app.domain.identity.models import (
    AuthorizedTenantContext,
    MembershipStatus,
    Permission,
    TenantMembership,
)
from app.domain.implementations import (
    ImplementationInformation,
    ImplementationStatus,
    OscalImplementationStatus,
)
from app.main import app
from app.persistence.command_boundary import (
    INSTALLATION_GATE_KEY,
    INSTALLATION_GATE_SQL,
    CommandAuthorizationDenied,
    CommandBoundary,
    CommandLimits,
    CommandOutcomeUnknown,
    CommandRetryExhausted,
    InstallationGateTimeout,
    RetryableCommandRollback,
    holds_installation_gate,
    run_command,
    snapshot_read_transaction,
)
from app.persistence.database_roles import RUNTIME_ROLE
from app.persistence.identity import SQLIdentityRepository
from app.persistence.models import (
    CatalogRecord,
    CatalogRevisionRecord,
    ControlImplementationRecord,
    ProfileRecord,
    SystemSecurityPlanImplementationRecord,
    SystemSecurityPlanVersionRecord,
)
from app.persistence.repositories import SQLAlchemyUnitOfWork
from tests.runtime_workflow import (
    CATALOG_FIXTURE,
    EXAMPLES,
    RuntimeGraph,
    build_runtime_graph,
    mapping_pairs,
    plan_working_data,
    result_working_data,
)
from tests.test_assessment_results import _native_import_payload

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

ROOT = Path(__file__).resolve().parents[3]
GATE_HI, GATE_LO = INSTALLATION_GATE_KEY >> 32, INSTALLATION_GATE_KEY & 0xFFFFFFFF
LIMITS = CommandLimits(
    gate_timeout_ms=10_000,
    lock_timeout_ms=5_000,
    statement_timeout_ms=30_000,
    transaction_timeout_ms=60_000,
    max_attempts=3,
    retry_backoff_ms=0,
)
WAIT_SECONDS = 10.0


# --- Helpers ------------------------------------------------------------------------------


def _boundary(
    factory: sessionmaker[Session],
    *,
    limits: CommandLimits = LIMITS,
    authorize: Callable[[Session], None] | None = None,
) -> CommandBoundary:
    return CommandBoundary(factory, limits, operation="test", authorize=authorize)


@contextmanager
def hold_gate(engine: Engine) -> Iterator[int]:
    """Hold the installation gate on an independent connection; yield its backend pid."""
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(INSTALLATION_GATE_SQL))
            yield connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        finally:
            transaction.rollback()


def _gate_waiters(observer: Engine) -> list[int]:
    with observer.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND NOT granted "
                    "AND classid::bigint = :hi AND objid::bigint = :lo AND objsubid = 1"
                ),
                {"hi": GATE_HI, "lo": GATE_LO},
            ).scalars()
        )


def _wait_for_gate_waiter(observer: Engine, future: Future) -> int:
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        waiters = _gate_waiters(observer)
        if waiters:
            return waiters[0]
        if future.done():
            future.result()  # surface the error
            pytest.fail("The operation completed without waiting for the installation gate.")
        time.sleep(0.02)
    pytest.fail("The operation did not wait for the installation gate.")


def run_behind_gate(holder: Engine, observer: Engine, operation: Callable[[], Any]) -> Future:
    """Start ``operation`` while the gate is held, prove it waits on the gate, release."""
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with hold_gate(holder):
            future = executor.submit(operation)
            _wait_for_gate_waiter(observer, future)
            time.sleep(0.1)
            assert not future.done()
        future.result(timeout=WAIT_SECONDS)  # completes once the gate is released
        return future
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _gate_available(engine: Engine) -> bool:
    with engine.connect() as connection:
        with connection.begin():
            return bool(
                connection.execute(
                    text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": INSTALLATION_GATE_KEY}
                ).scalar_one()
            )


def _owner_scalar(owner: sessionmaker[Session], sql: str, **params: object) -> Any:
    with owner.begin() as session:
        return session.execute(text(sql), params).scalar_one()


def _information(description: str) -> ImplementationInformation:
    return ImplementationInformation(
        description,
        ImplementationStatus.IN_PROGRESS,
        [],
        [],
        OscalImplementationStatus.IMPLEMENTED,
        None,
    )


@pytest.fixture
def graph(
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    owner_cleanup,
) -> RuntimeGraph:
    return build_runtime_graph(runtime_session_factory, owner_session_factory)


@pytest.fixture(scope="module")
def shared_graph(runtime_engine: Engine, owner_engine: Engine) -> RuntimeGraph:
    return build_runtime_graph(
        sessionmaker(bind=runtime_engine, expire_on_commit=False),
        sessionmaker(bind=owner_engine, expire_on_commit=False),
    )


# --- Gate contract ------------------------------------------------------------------------


def test_gate_is_the_single_adr_0029_key_and_no_secondary_seed_key_remains() -> None:
    assert INSTALLATION_GATE_KEY == 8188815197680786
    assert INSTALLATION_GATE_SQL == "SELECT pg_advisory_xact_lock(8188815197680786)"
    compose_seed = (ROOT / "infrastructure/docker/seed-demo-catalog.py").read_text()
    assert "5506136920904621" not in compose_seed
    assert "pg_advisory_lock(" not in compose_seed
    sources = [path.read_text() for path in (ROOT / "apps/api/app").rglob("*.py") if path.is_file()]
    assert not any("pg_advisory_lock(" in source for source in sources)  # no session-level lock


def test_every_rest_mutation_runs_through_the_command_boundary() -> None:
    def walk(routes: list[Any]) -> Iterator[Any]:
        for route in routes:
            nested = getattr(route, "original_router", None)
            if nested is not None:
                yield from walk(nested.routes)
            else:
                yield route

    mutating = [
        route
        for route in walk(app.routes)
        if getattr(route, "methods", None) and route.methods & {"POST", "PUT", "PATCH", "DELETE"}
    ]
    assert mutating
    missing = []
    for route in mutating:
        source = inspect.getsource(route.endpoint)
        if "run_api_command" not in source and "_import(" not in source:
            missing.append(route.path)
    assert missing == []
    import_source = inspect.getsource(importlib.import_module("app.api.catalog_import_routes"))
    assert "run_api_command" in import_source and "tenant_command_boundary" in import_source


def test_first_business_statement_is_the_gate(
    runtime_engine: Engine, runtime_session_factory: sessionmaker[Session], graph: RuntimeGraph
) -> None:
    statements: list[str] = []
    capturing = {"on": False}

    def record(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        if capturing["on"]:
            statements.append(" ".join(statement.split()))

    def capture_session_factory() -> Session:
        session = runtime_session_factory()

        @event.listens_for(session, "after_begin")
        def _start(session, transaction, connection):  # noqa: ANN001
            capturing["on"] = True  # after checkout/role verification, before any SQL

        return session

    profile = ProfileService(lambda: runtime_session_factory.begin()).get(
        graph.tenant_id, graph.ids["profile_id"]
    )
    event.listen(runtime_engine, "before_cursor_execute", record)
    try:
        boundary = CommandBoundary(capture_session_factory, LIMITS, operation="test")
        ProfileService(boundary).update(
            graph.tenant_id,
            profile.id,
            profile.concurrency_version,
            "Gated",
            None,
            "x",
            list(profile.imports),
        )
    finally:
        capturing["on"] = False
        event.remove(runtime_engine, "before_cursor_execute", record)
    assert statements[0].startswith("SELECT set_config('lock_timeout'")
    assert statements[1] == INSTALLATION_GATE_SQL
    assert statements[2].startswith("SELECT set_config('lock_timeout'")  # narrowed after gate
    assert any(item.startswith("UPDATE profiles") for item in statements[3:])
    assert INSTALLATION_GATE_SQL not in statements[3:]  # nested service: no second acquisition


# --- Gate participation -------------------------------------------------------------------


def _profile_update(g: RuntimeGraph, scope: Any, read: Any) -> None:
    profile = ProfileService(read).get(g.tenant_id, g.ids["profile_id"])
    ProfileService(scope).update(
        g.tenant_id,
        profile.id,
        profile.concurrency_version,
        f"P {uuid4()}",
        None,
        "x",
        list(profile.imports),
    )


def _profile_create(g: RuntimeGraph, scope: Any, read: Any) -> None:
    catalog, revision, control = g.ids["source"]
    ProfileService(scope).create(g.tenant_id, catalog, revision, "Gated profile", [control])


def _mapping_update(g: RuntimeGraph, scope: Any, read: Any) -> None:
    collection = MappingService(read).get(g.tenant_id, g.ids["mapping_id"])
    MappingService(scope).update(
        g.tenant_id, collection.id, collection.concurrency_version, g.actor, "M", "x",
        mapping_pairs(g, justification=str(uuid4())),
    )  # fmt: skip


def _definition_update(g: RuntimeGraph, scope: Any, read: Any) -> None:
    definition = ComponentDefinitionService(read).get(g.tenant_id, g.ids["definition_id"])
    from app.application.component_definitions import ComponentInput, ComponentRequirementInput

    existing = definition.components[0]
    ComponentDefinitionService(scope).update(
        g.tenant_id,
        g.actor_id,
        definition.id,
        definition.concurrency_version,
        f"D {uuid4()}",
        [
            ComponentInput(
                existing.id,
                existing.type,
                existing.title,
                f"Guidance {uuid4()}",
                [
                    ComponentRequirementInput(
                        g.ids["catalog_id"], g.ids["revision_id"], g.ids["control"], "Apply."
                    )
                ],
            )
        ],
    )


def _implementation_create(g: RuntimeGraph, scope: Any, read: Any) -> None:
    ImplementationService(scope).create(
        g.tenant_id, g.actor_id, g.ids["catalog_id"], g.ids["revision_id"], g.ids["control"],
        None, None, _information("Gated implementation."),
    )  # fmt: skip


def _implementation_update(g: RuntimeGraph, scope: Any, read: Any) -> None:
    implementation = ImplementationService(read).get(g.tenant_id, g.ids["implementation_id"])
    ImplementationService(scope).update(
        g.tenant_id,
        g.actor_id,
        implementation.id,
        expected_version=implementation.concurrency_version,
        information=_information(f"Updated {uuid4()}"),
    )


def _system_create(g: RuntimeGraph, scope: Any, read: Any) -> None:
    SystemSecurityPlanService(scope).create_system(
        g.tenant_id,
        g.actor_id,
        name=f"System {uuid4()}",
        organization_id=None,
        description=None,
        system_boundary=None,
        system_ids=[{"id": f"s-{uuid4()}", "identifier_type": "https://example.test/id"}],
        information_types=[{"title": "Data", "description": "Data."}],
        operational_status="operational",
        status_remarks=None,
        security_sensitivity_level=None,
    )


def _ssp_update(g: RuntimeGraph, scope: Any, read: Any) -> None:
    plan = SystemSecurityPlanService(read).get_plan(g.tenant_id, g.ids["ssp_id"])
    SystemSecurityPlanService(scope).update_plan(
        g.tenant_id, g.actor_id, plan["id"], expected_version=plan["concurrency_version"],
        title=f"SSP {uuid4()}", control_implementation_description="x",
    )  # fmt: skip


def _ssp_publish(g: RuntimeGraph, scope: Any, read: Any) -> None:
    plan = SystemSecurityPlanService(read).get_plan(g.tenant_id, g.ids["ssp_id"])
    SystemSecurityPlanService(scope).create_version(
        g.tenant_id, g.actor_id, plan["id"], expected_version=plan["concurrency_version"]
    )


def _ap_update(g: RuntimeGraph, scope: Any, read: Any) -> None:
    plan = AssessmentPlanService(read).get_plan(g.tenant_id, g.ids["ap_id"])
    AssessmentPlanService(scope).update_plan(
        g.tenant_id, g.actor_id, plan["id"], expected_version=plan["concurrency_version"],
        title=f"AP {uuid4()}", description="x",
        working_data=plan_working_data(g.ids["control"], g.ids["subject_uuid"]),
    )  # fmt: skip


def _ar_update(g: RuntimeGraph, scope: Any, read: Any) -> None:
    result = AssessmentResultService(read).get_result(g.tenant_id, g.ids["ar_id"])
    AssessmentResultService(scope).update_result(
        g.tenant_id, g.actor_id, result["id"], expected_version=result["concurrency_version"],
        title=f"AR {uuid4()}", description="x",
        working_data=result_working_data(g.ids["control"], g.ids["subject_uuid"]),
    )  # fmt: skip


def _ar_import(g: RuntimeGraph, scope: Any, read: Any) -> None:
    payload = _native_import_payload(
        tenant_id=g.tenant_id,
        plan_id=g.ids["ap_id"],
        plan_version_id=g.ids["ap_version_id"],
        control_id=g.ids["control"],
        subject_uuid=UUID(g.ids["subject_uuid"]),
    )
    AssessmentResultService(scope).import_result(
        g.tenant_id,
        g.actor_id,
        assessment_plan_id=g.ids["ap_id"],
        assessment_plan_version_id=g.ids["ap_version_id"],
        document=payload,
    )


def _catalog_revision(g: RuntimeGraph, scope: Any, read: Any) -> None:
    import json

    GrcService(lambda: SQLAlchemyUnitOfWork(session_scope=scope)).create_draft_catalog_revision(
        g.tenant_id, g.ids["catalog_id"], json.loads(CATALOG_FIXTURE.read_text())
    )


def _catalog_import(g: RuntimeGraph, scope: Any, read: Any) -> None:
    CatalogImportService(lambda: SQLAlchemyUnitOfWork(session_scope=scope)).import_catalog(
        g.tenant_id, (EXAMPLES / "sample-data-handling.json").read_bytes()
    )


ENTRY_POINTS = {
    "profile.create": _profile_create,
    "profile.update": _profile_update,
    "mapping.update": _mapping_update,
    "component_definition.update": _definition_update,
    "implementation.create": _implementation_create,
    "implementation.update": _implementation_update,
    "system.create": _system_create,
    "ssp.update": _ssp_update,
    "ssp.publish": _ssp_publish,
    "assessment_plan.update": _ap_update,
    "assessment_result.update": _ar_update,
    "assessment_result.import": _ar_import,
    "catalog.revision": _catalog_revision,
    "catalog.import": _catalog_import,
}


@pytest.mark.parametrize("entry", sorted(ENTRY_POINTS))
@pytest.mark.parametrize("holder_role", ["runtime", "owner"])
def test_mutation_entry_points_wait_for_the_gate(
    entry: str,
    holder_role: str,
    shared_graph: RuntimeGraph,
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    """Command-boundary mutations wait while another transaction (any role) holds the gate."""
    runtime = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    holder = runtime_engine if holder_role == "runtime" else owner_engine
    read = lambda: snapshot_read_transaction(runtime)  # noqa: E731
    run_behind_gate(
        holder, owner_engine, lambda: ENTRY_POINTS[entry](shared_graph, _boundary(runtime), read)
    )
    assert _gate_available(owner_engine)


@pytest.mark.parametrize("entry", ["profile.update", "ssp.publish", "catalog.revision"])
def test_direct_service_writers_participate_in_the_gate(
    entry: str, shared_graph: RuntimeGraph, runtime_engine: Engine, owner_engine: Engine
) -> None:
    """Without a boundary (direct service use, seeds) services take the gate themselves."""
    runtime = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    scope = lambda: runtime.begin()  # noqa: E731
    run_behind_gate(
        runtime_engine, owner_engine, lambda: ENTRY_POINTS[entry](shared_graph, scope, scope)
    )


def test_different_tenants_and_systems_share_one_gate(
    shared_graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    other = build_runtime_graph(runtime_session_factory, owner_session_factory)
    assert other.tenant_id != shared_graph.tenant_id
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    with ThreadPoolExecutor(max_workers=1) as executor:
        # A command in tenant A holds the gate (blocked before commit); tenant B waits.
        inside = threading.Event()
        release = threading.Event()

        def tenant_a() -> None:
            with _boundary(runtime_session_factory).transaction() as session:
                assert holds_installation_gate(session)
                inside.set()
                assert release.wait(WAIT_SECONDS)

        first = executor.submit(tenant_a)
        assert inside.wait(WAIT_SECONDS)
        second_executor = ThreadPoolExecutor(max_workers=1)
        try:
            second = second_executor.submit(
                _ssp_update, other, _boundary(runtime_session_factory), read
            )
            _wait_for_gate_waiter(owner_engine, second)
            assert not second.done()
            release.set()
            first.result(timeout=WAIT_SECONDS)
            second.result(timeout=WAIT_SECONDS)
        finally:
            release.set()
            second_executor.shutdown(wait=False, cancel_futures=True)


def test_pure_reads_and_identity_resolution_proceed_while_gate_is_held(
    shared_graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    g = shared_graph
    with hold_gate(owner_engine):
        with ThreadPoolExecutor(max_workers=1) as executor:

            def reads() -> None:
                assert ProfileService(read).get(g.tenant_id, g.ids["profile_id"])
                assert ProfileService(read).list(g.tenant_id, limit=10, offset=0).total >= 1
                ssp = SystemSecurityPlanService(read)
                assert ssp.validate_plan(g.tenant_id, g.ids["ssp_id"])["valid"]
                ComplianceExplorerService(read).project(
                    g.tenant_id, g.ids["system_id"], [g.ids["profile_id"]], limit=10, offset=0
                )
                assert ImplementationService(read).get(g.tenant_id, g.ids["implementation_id"])
                assert MappingService(read).get(g.tenant_id, g.ids["mapping_id"])
                with runtime_session_factory.begin() as session:  # ungated identity upsert
                    SQLIdentityRepository(session).get_or_create(
                        issuer="https://issuer.example.test",
                        subject=f"while-gated-{uuid4()}",
                        display_name="Reader",
                        email=None,
                    )

            executor.submit(reads).result(timeout=WAIT_SECONDS)
        assert _gate_waiters(owner_engine) == []


def test_locking_select_is_rejected_in_snapshot_reads(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    with pytest.raises(DBAPIError) as raised:
        with snapshot_read_transaction(runtime_session_factory) as session:
            session.execute(select(ProfileRecord.id).limit(1).with_for_update())
    assert raised.value.orig.sqlstate == "25006"  # read_only_sql_transaction


# --- Transaction ownership ----------------------------------------------------------------


def test_commit_and_rollback_release_the_gate(
    runtime_session_factory: sessionmaker[Session], owner_engine: Engine
) -> None:
    boundary = _boundary(runtime_session_factory)
    with boundary.transaction() as session:
        assert holds_installation_gate(session)
        assert not _gate_available(owner_engine)
        isolation = session.execute(text("SHOW transaction_isolation")).scalar_one()
        assert isolation == "read committed"
    assert _gate_available(owner_engine)
    with pytest.raises(RuntimeError, match="boom"):
        with boundary.transaction():
            assert not _gate_available(owner_engine)
            raise RuntimeError("boom")
    assert _gate_available(owner_engine)


def test_nested_savepoints_share_outer_gate_and_outer_rollback_undoes_everything(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    title = f"nested-{uuid4()}"
    with pytest.raises(RuntimeError, match="outer failure"):
        with _boundary(runtime_session_factory).transaction() as session:
            connection = session.connection()
            pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
            nested = sessionmaker(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            )
            # Nested service writes join the outer transaction through savepoints.
            GrcService(lambda: SQLAlchemyUnitOfWork(nested)).create_catalog(
                graph.tenant_id, title, CatalogOriginType.CUSTOM
            )
            catalog, revision, control = graph.ids["source"]
            ProfileService(lambda: nested.begin()).create(
                graph.tenant_id, catalog, revision, title, [control]
            )
            # A failing nested operation rolls back only its savepoint ...
            with pytest.raises(RuntimeError, match="nested failure"):
                with nested.begin() as inner:
                    inner.execute(text(INSTALLATION_GATE_SQL))
                    raise RuntimeError("nested failure")
            # ... and never releases the gate held by the outer command.
            assert not _gate_available(owner_engine)
            assert (
                connection.execute(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE pid = :pid AND locktype = 'advisory'"
                        " AND granted AND classid::bigint = :hi AND objid::bigint = :lo"
                    ),
                    {"pid": pid, "hi": GATE_HI, "lo": GATE_LO},
                ).scalar_one()
                == 1
            )
            assert (
                session.scalar(select(CatalogRecord.id).where(CatalogRecord.name == title))
                is not None
            )
            raise RuntimeError("outer failure")
    assert _gate_available(owner_engine)
    assert _owner_scalar(owner_session_factory, "SELECT count(*) FROM catalogs WHERE name = :t",
                         t=title) == 0  # fmt: skip
    assert _owner_scalar(owner_session_factory, "SELECT count(*) FROM profiles WHERE title = :t",
                         t=title) == 0  # fmt: skip


def test_boundary_rejects_a_session_with_preexisting_state(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    used = runtime_session_factory()
    used.execute(text("SELECT 1"))
    with pytest.raises(RuntimeError, match="fresh Session"):
        with CommandBoundary(lambda: used, LIMITS).transaction():
            pass
    used.close()


def test_pool_reuse_does_not_leak_transaction_state(
    database_role_urls: dict[str, str],
) -> None:
    from app.persistence.database_roles import create_role_engine

    engine = create_role_engine(
        database_role_urls[RUNTIME_ROLE], RUNTIME_ROLE, poolclass=QueuePool, pool_size=1,
        max_overflow=0,
    )  # fmt: skip
    try:
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        with pytest.raises(RuntimeError):
            with _boundary(factory).transaction() as session:
                first_pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
                raise RuntimeError("fail after gate")
        with _boundary(factory).transaction() as session:
            assert session.execute(text("SELECT pg_backend_pid()")).scalar_one() == first_pid
        with engine.connect() as connection:
            state = connection.execute(
                text(
                    "SELECT pg_backend_pid(), current_setting('lock_timeout'), "
                    "current_setting('statement_timeout'), "
                    "current_setting('transaction_isolation'), "
                    "(SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() "
                    "AND locktype = 'advisory')"
                )
            ).one()
        assert state[0] == first_pid
        assert tuple(state[1:]) == ("0", "0", "read committed", 0)
    finally:
        engine.dispose()


# --- Concurrency semantics ----------------------------------------------------------------


def _run_two_ordered(
    first: Callable[[threading.Event], Any], second: Callable[[], Any], observer: Engine
) -> tuple[Future, Future]:
    """``first`` holds its gated transaction until ``second`` is proven to wait on the gate."""
    release = threading.Event()
    executor = ThreadPoolExecutor(max_workers=2)
    try:
        a = executor.submit(first, release)
        deadline = time.monotonic() + WAIT_SECONDS
        while not _gate_holders(observer) and time.monotonic() < deadline:
            time.sleep(0.02)
        b = executor.submit(second)
        _wait_for_gate_waiter(observer, b)
        release.set()
        for future in (a, b):
            try:
                future.result(timeout=WAIT_SECONDS)
            except Exception:  # noqa: BLE001,S110 - callers assert outcomes
                pass
        return a, b
    finally:
        release.set()
        executor.shutdown(wait=False, cancel_futures=True)


def _gate_holders(observer: Engine) -> list[int]:
    with observer.connect() as connection:
        return list(
            connection.execute(
                text(
                    "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted "
                    "AND classid::bigint = :hi AND objid::bigint = :lo AND objsubid = 1"
                ),
                {"hi": GATE_HI, "lo": GATE_LO},
            ).scalars()
        )


def test_waiting_command_rechecks_its_original_token_after_the_gate(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    profile = ProfileService(read).get(graph.tenant_id, graph.ids["profile_id"])
    token = profile.concurrency_version

    def winner(release: threading.Event):
        with _boundary(runtime_session_factory).transaction() as session:
            updated = ProfileService(lambda: _joined(session)).update(
                graph.tenant_id, profile.id, token, "Winner", None, "w", list(profile.imports)
            )
            assert release.wait(WAIT_SECONDS)
            return updated

    def loser():
        return ProfileService(_boundary(runtime_session_factory)).update(
            graph.tenant_id, profile.id, token, "Loser", None, "l", list(profile.imports)
        )

    first, second = _run_two_ordered(winner, loser, owner_engine)
    assert first.result().concurrency_version == token + 1
    with pytest.raises(StaleProfileUpdate) as stale:
        second.result()
    assert (stale.value.expected_version, stale.value.current_version) == (token, token + 1)
    current = ProfileService(read).get(graph.tenant_id, profile.id)
    assert (current.title, current.concurrency_version) == ("Winner", token + 1)


@contextmanager
def _joined(session: Session) -> Iterator[Session]:
    """Expose the boundary's Session to a service as its (non-committing) scope."""
    yield session
    session.flush()


def test_dual_token_association_waits_and_rejects_a_stale_implementation_token(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    implementation = ImplementationService(runtime_session_factory.begin).create(
        graph.tenant_id, graph.actor_id, graph.ids["catalog_id"], graph.ids["revision_id"],
        graph.ids["control"], None, None, _information("Dual token."),
    )  # fmt: skip
    plan = SystemSecurityPlanService(read).get_plan(graph.tenant_id, graph.ids["ssp_id"])

    def bump_implementation(release: threading.Event):
        with _boundary(runtime_session_factory).transaction() as session:
            ImplementationService(lambda: _joined(session)).update(
                graph.tenant_id, graph.actor_id, implementation.id,
                expected_version=implementation.concurrency_version,
                information=_information("Changed while the association waited."),
            )  # fmt: skip
            assert release.wait(WAIT_SECONDS)

    def associate():
        service = SystemSecurityPlanService(_boundary(runtime_session_factory))
        return service.associate_implementation(
            graph.tenant_id, graph.actor_id, plan["id"], implementation.id,
            graph.ids["component_id"], expected_version=plan["concurrency_version"],
            expected_implementation_version=implementation.concurrency_version,
        )  # fmt: skip

    _, waited = _run_two_ordered(bump_implementation, associate, owner_engine)
    with pytest.raises(StaleImplementationUpdate) as stale:
        waited.result()
    assert stale.value.current_version == implementation.concurrency_version + 1
    after = SystemSecurityPlanService(read).get_plan(graph.tenant_id, plan["id"])
    assert after["concurrency_version"] == plan["concurrency_version"]
    bound = ImplementationService(read).get(graph.tenant_id, implementation.id)
    assert (bound.system_id, bound.system_component_id) == (None, None)


def test_parallel_catalog_revision_allocation_is_gapless_and_unique(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    import json

    document = json.loads(CATALOG_FIXTURE.read_text())
    catalog = GrcService(lambda: SQLAlchemyUnitOfWork(runtime_session_factory)).create_catalog(
        graph.tenant_id, f"Parallel {uuid4()}", CatalogOriginType.CUSTOM
    )
    barrier = threading.Barrier(6, timeout=WAIT_SECONDS)

    def allocate() -> int:
        boundary = _boundary(runtime_session_factory)
        service = GrcService(lambda: SQLAlchemyUnitOfWork(session_scope=boundary.transaction))
        barrier.wait()
        return service.create_draft_catalog_revision(
            graph.tenant_id, catalog.id, document
        ).revision_number

    with ThreadPoolExecutor(max_workers=6) as executor:
        numbers = [f.result(timeout=30) for f in [executor.submit(allocate) for _ in range(6)]]
    assert sorted(numbers) == [1, 2, 3, 4, 5, 6]
    with owner_session_factory.begin() as session:
        persisted = session.scalars(
            select(CatalogRevisionRecord.revision_number)
            .where(CatalogRevisionRecord.catalog_id == catalog.id)
            .order_by(CatalogRevisionRecord.revision_number)
        ).all()
    assert persisted == [1, 2, 3, 4, 5, 6]


def _new_component(graph: RuntimeGraph, factory: sessionmaker[Session]) -> UUID:
    """A fresh component on the graph system (one contribution per control and component)."""
    component = SystemSecurityPlanService(factory.begin).create_component(
        graph.tenant_id, graph.actor_id, graph.ids["system_id"], component_type="service",
        title=f"Component {uuid4()}", description="Deployment.", purpose=None,
        status="operational", status_remarks=None,
    )  # fmt: skip
    return component["id"]


def _second_system_plan(graph: RuntimeGraph, factory: sessionmaker[Session]) -> dict[str, Any]:
    ssp = SystemSecurityPlanService(factory.begin)
    system = ssp.create_system(
        graph.tenant_id, graph.actor_id, name=f"Second {uuid4()}", organization_id=None,
        description=None, system_boundary=None,
        system_ids=[{"id": f"s-{uuid4()}", "identifier_type": "https://example.test/id"}],
        information_types=[{"title": "Data", "description": "Data."}],
        operational_status="operational", status_remarks=None, security_sensitivity_level=None,
    )  # fmt: skip
    component = ssp.create_component(
        graph.tenant_id, graph.actor_id, system["id"], component_type="service",
        title="Second service", description="Deployment.", purpose=None,
        status="operational", status_remarks=None,
    )  # fmt: skip
    plan = ssp.create_plan(
        graph.tenant_id, graph.actor_id, system["id"], catalog_id=graph.ids["catalog_id"],
        revision_id=graph.ids["revision_id"], title="Second SSP",
        control_implementation_description=None,
    )  # fmt: skip
    return {"system": system, "component": component, "plan": plan}


def test_two_systems_sharing_revision_and_implementation_keep_binding_integrity(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    first_plan = SystemSecurityPlanService(read).get_plan(graph.tenant_id, graph.ids["ssp_id"])
    first_component = _new_component(graph, runtime_session_factory)
    first_plan = SystemSecurityPlanService(read).get_plan(graph.tenant_id, graph.ids["ssp_id"])
    second = _second_system_plan(graph, runtime_session_factory)
    shared = ImplementationService(runtime_session_factory.begin).create(
        graph.tenant_id, graph.actor_id, graph.ids["catalog_id"], graph.ids["revision_id"],
        graph.ids["control"], None, None, _information("Shared."),
    )  # fmt: skip
    barrier = threading.Barrier(2, timeout=WAIT_SECONDS)

    def associate(plan: dict[str, Any], component: UUID) -> Any:
        service = SystemSecurityPlanService(_boundary(runtime_session_factory))
        barrier.wait()
        try:
            return service.associate_implementation(
                graph.tenant_id, graph.actor_id, plan["id"], shared.id, component,
                expected_version=plan["concurrency_version"],
                expected_implementation_version=shared.concurrency_version,
            )  # fmt: skip
        except (InvalidSystemSecurityPlan, StaleImplementationUpdate) as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(associate, first_plan, first_component),
            executor.submit(associate, second["plan"], second["component"]["id"]),
        ]
        outcomes = [future.result(timeout=30) for future in futures]
    succeeded = [item for item in outcomes if isinstance(item, dict)]
    rejected = [item for item in outcomes if isinstance(item, Exception)]
    assert len(succeeded) == 1 and len(rejected) == 1
    # The loser waited for the gate, re-read the implementation and saw the newer token.
    assert isinstance(rejected[0], StaleImplementationUpdate)
    with owner_session_factory.begin() as session:
        record = session.get(ControlImplementationRecord, shared.id)
        associations = session.scalars(
            select(SystemSecurityPlanImplementationRecord).where(
                SystemSecurityPlanImplementationRecord.implementation_id == shared.id
            )
        ).all()
    assert len(associations) == 1
    assert record.system_id == associations[0].system_id
    assert record.concurrency_version == shared.concurrency_version + 1
    assert associations[0].revision_id == graph.ids["revision_id"]


def test_parallel_association_and_removal_with_one_token_admit_exactly_one(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    ssp = SystemSecurityPlanService(runtime_session_factory.begin)
    extra = ImplementationService(runtime_session_factory.begin).create(
        graph.tenant_id, graph.actor_id, graph.ids["catalog_id"], graph.ids["revision_id"],
        graph.ids["control"], None, None, _information("Extra."),
    )  # fmt: skip
    extra_component = _new_component(graph, runtime_session_factory)
    plan = SystemSecurityPlanService(read).get_plan(graph.tenant_id, graph.ids["ssp_id"])
    token = plan["concurrency_version"]
    barrier = threading.Barrier(2, timeout=WAIT_SECONDS)

    def add() -> Any:
        service = SystemSecurityPlanService(_boundary(runtime_session_factory))
        barrier.wait()
        try:
            return service.associate_implementation(
                graph.tenant_id, graph.actor_id, plan["id"], extra.id, extra_component,
                expected_version=token, expected_implementation_version=extra.concurrency_version,
            )  # fmt: skip
        except StaleSystemSecurityPlanUpdate as error:
            return error

    def remove() -> Any:
        service = SystemSecurityPlanService(_boundary(runtime_session_factory))
        barrier.wait()
        try:
            return service.remove_implementation(
                graph.tenant_id, graph.actor_id, plan["id"], graph.ids["implementation_id"],
                expected_version=token,
            )  # fmt: skip
        except StaleSystemSecurityPlanUpdate as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = [f.result(timeout=30) for f in (executor.submit(add), executor.submit(remove))]
    winners = [item for item in outcomes if isinstance(item, dict)]
    losers = [item for item in outcomes if isinstance(item, StaleSystemSecurityPlanUpdate)]
    assert len(winners) == 1 and len(losers) == 1
    assert losers[0].current_version == token + 1
    final = ssp.get_plan(graph.tenant_id, plan["id"])
    assert final["concurrency_version"] == token + 1
    count = _owner_scalar(
        owner_session_factory,
        "SELECT count(*) FROM system_security_plan_implementations "
        "WHERE system_security_plan_id = :id",
        id=plan["id"],
    )
    assert count == (2 if "implementation_concurrency_version" in winners[0] else 0)


def test_parallel_publication_preserves_digest_deduplication(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    plan = SystemSecurityPlanService(read).get_plan(graph.tenant_id, graph.ids["ssp_id"])
    before = _owner_scalar(
        owner_session_factory,
        "SELECT count(*) FROM system_security_plan_versions WHERE system_security_plan_id = :id",
        id=plan["id"],
    )
    barrier = threading.Barrier(2, timeout=WAIT_SECONDS)

    def publish() -> Any:
        service = SystemSecurityPlanService(_boundary(runtime_session_factory))
        barrier.wait()
        try:
            return service.create_version(
                graph.tenant_id, graph.actor_id, plan["id"],
                expected_version=plan["concurrency_version"],
            )  # fmt: skip
        except StaleSystemSecurityPlanUpdate as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = [f.result(timeout=30) for f in [executor.submit(publish) for _ in range(2)]]
    published = [item for item in outcomes if isinstance(item, dict)]
    # The build-time graph already published this content: both see the same digest. Either
    # both reuse it (no token change) or, if content changed, exactly one creates a version.
    if all(not item["created"] for item in published) and len(published) == 2:
        assert published[0]["id"] == published[1]["id"]
        expected_count = before
    else:
        assert sum(1 for item in published if item["created"]) == 1
        expected_count = before + 1
    after = _owner_scalar(
        owner_session_factory,
        "SELECT count(*) FROM system_security_plan_versions WHERE system_security_plan_id = :id",
        id=plan["id"],
    )
    assert after == expected_count
    with owner_session_factory.begin() as session:
        digests = session.scalars(
            select(SystemSecurityPlanVersionRecord.content_sha256).where(
                SystemSecurityPlanVersionRecord.system_security_plan_id == plan["id"]
            )
        ).all()
    assert len(digests) == len(set(digests))


def test_parallel_publication_after_change_creates_one_version_and_rejects_stale(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    ssp = SystemSecurityPlanService(runtime_session_factory.begin)
    plan = ssp.get_plan(graph.tenant_id, graph.ids["ssp_id"])
    changed = ssp.update_plan(
        graph.tenant_id, graph.actor_id, plan["id"], expected_version=plan["concurrency_version"],
        title="Changed before publication", control_implementation_description="Changed.",
    )  # fmt: skip
    token = changed["concurrency_version"]
    barrier = threading.Barrier(2, timeout=WAIT_SECONDS)

    def publish() -> Any:
        service = SystemSecurityPlanService(_boundary(runtime_session_factory))
        barrier.wait()
        try:
            return service.create_version(
                graph.tenant_id, graph.actor_id, plan["id"], expected_version=token
            )
        except StaleSystemSecurityPlanUpdate as error:
            return error

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = [f.result(timeout=30) for f in [executor.submit(publish) for _ in range(2)]]
    created = [item for item in outcomes if isinstance(item, dict) and item["created"]]
    stale = [item for item in outcomes if isinstance(item, StaleSystemSecurityPlanUpdate)]
    assert len(created) == 1 and len(stale) == 1
    assert stale[0].current_version == token + 1
    replay = SystemSecurityPlanService(_boundary(runtime_session_factory)).create_version(
        graph.tenant_id, graph.actor_id, plan["id"], expected_version=token + 1
    )
    assert not replay["created"] and replay["id"] == created[0]["id"]
    assert (
        SystemSecurityPlanService(read).get_plan(graph.tenant_id, plan["id"])["concurrency_version"]
        == token + 1
    )
    stored = _owner_scalar(
        owner_session_factory,
        "SELECT document->'system-security-plan'->'metadata'->>'title' "
        "FROM system_security_plan_versions WHERE id = :id",
        id=created[0]["id"],
    )
    assert stored is not None


def test_parallel_native_ar_imports_replay_without_duplicates(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    payload = _native_import_payload(
        tenant_id=graph.tenant_id,
        plan_id=graph.ids["ap_id"],
        plan_version_id=graph.ids["ap_version_id"],
        control_id=graph.ids["control"],
        subject_uuid=UUID(graph.ids["subject_uuid"]),
    )
    barrier = threading.Barrier(3, timeout=WAIT_SECONDS)

    def submit() -> tuple[UUID, bool]:
        service = AssessmentResultService(_boundary(runtime_session_factory))
        barrier.wait()
        result, created = service.import_result(
            graph.tenant_id, graph.actor_id, assessment_plan_id=graph.ids["ap_id"],
            assessment_plan_version_id=graph.ids["ap_version_id"], document=payload,
        )  # fmt: skip
        return result["id"], created

    with ThreadPoolExecutor(max_workers=3) as executor:
        outcomes = [f.result(timeout=30) for f in [executor.submit(submit) for _ in range(3)]]
    assert len({item[0] for item in outcomes}) == 1
    assert sorted(item[1] for item in outcomes) == [False, False, True]
    count = _owner_scalar(
        owner_session_factory,
        "SELECT count(*) FROM assessment_results WHERE source_document_uuid = :uuid",
        uuid=payload["assessment-results"]["uuid"],
    )
    assert count == 1


# --- Failure and retry --------------------------------------------------------------------


def test_gate_acquisition_timeout_fails_without_effects(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    before = ProfileService(read).get(graph.tenant_id, graph.ids["profile_id"])
    short = CommandLimits(
        gate_timeout_ms=200,
        lock_timeout_ms=200,
        statement_timeout_ms=5_000,
        transaction_timeout_ms=10_000,
        max_attempts=3,
        retry_backoff_ms=0,
    )
    attempts = {"count": 0}

    def operation() -> None:
        attempts["count"] += 1
        ProfileService(_boundary(runtime_session_factory, limits=short)).update(
            graph.tenant_id,
            before.id,
            before.concurrency_version,
            "Timed out",
            None,
            "t",
            list(before.imports),
        )

    with hold_gate(owner_engine):
        started = time.monotonic()
        with pytest.raises(InstallationGateTimeout) as raised:
            run_command(operation, limits=short, name="test.timeout")
        elapsed = time.monotonic() - started
    assert attempts["count"] == 1  # a timeout is not a known rollback eligible for retry
    assert 0.15 <= elapsed < 5
    assert raised.value.waited_ms >= 150
    after = ProfileService(read).get(graph.tenant_id, before.id)
    assert (after.title, after.concurrency_version) == (before.title, before.concurrency_version)


def _raise_serialization_failure(session: Session) -> None:
    session.execute(
        text(
            "DO $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = 'serialization_failure'; END $$"
        )
    )


def test_known_rollback_is_retried_with_fresh_session_gate_and_original_token(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    before = ProfileService(read).get(graph.tenant_id, graph.ids["profile_id"])
    token = before.concurrency_version
    observed: list[dict[str, Any]] = []

    def operation() -> Any:
        boundary = _boundary(runtime_session_factory)
        with boundary.transaction() as session:
            observed.append(
                {
                    "xid": session.execute(text("SELECT txid_current()")).scalar_one(),
                    "gated": holds_installation_gate(session),
                    "token": token,
                }
            )
            updated = ProfileService(lambda: _joined(session)).update(
                graph.tenant_id, before.id, token, "Retried", None, "r", list(before.imports)
            )
            if len(observed) == 1:
                _raise_serialization_failure(session)  # after the write: must be undone
            return updated

    result = run_command(operation, limits=LIMITS, name="test.retry")
    assert len(observed) == 2
    assert observed[0]["xid"] != observed[1]["xid"]
    assert all(item["gated"] for item in observed)
    assert all(item["token"] == token for item in observed)
    assert result.concurrency_version == token + 1  # no duplicate effect from attempt 1
    current = ProfileService(read).get(graph.tenant_id, before.id)
    assert (current.title, current.concurrency_version) == ("Retried", token + 1)


def test_retry_exhaustion_leaves_no_effects(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    before = ProfileService(read).get(graph.tenant_id, graph.ids["profile_id"])
    attempts = {"count": 0}

    def operation() -> None:
        attempts["count"] += 1
        with _boundary(runtime_session_factory).transaction() as session:
            ProfileService(lambda: _joined(session)).update(
                graph.tenant_id,
                before.id,
                before.concurrency_version,
                "Never",
                None,
                "n",
                list(before.imports),
            )
            _raise_serialization_failure(session)

    with pytest.raises(CommandRetryExhausted) as raised:
        run_command(operation, limits=LIMITS, name="test.exhausted")
    assert attempts["count"] == LIMITS.max_attempts == raised.value.attempts
    assert raised.value.sqlstate == "40001"
    after = ProfileService(read).get(graph.tenant_id, before.id)
    assert (after.title, after.concurrency_version) == (before.title, before.concurrency_version)


@pytest.mark.parametrize(
    "failure",
    [
        StaleProfileUpdate(uuid4(), 1, 2),
        CommandAuthorizationDenied(),
        InvalidSystemSecurityPlan([{"code": "x", "message": "invalid"}]),
        ValueError("invalid input"),
    ],
    ids=["stale", "denied", "invalid", "validation"],
)
def test_stale_denied_and_invalid_commands_are_never_retried(
    failure: Exception, runtime_session_factory: sessionmaker[Session]
) -> None:
    attempts = {"count": 0}

    def operation() -> None:
        attempts["count"] += 1
        with _boundary(runtime_session_factory).transaction():
            raise failure

    with pytest.raises(type(failure)):
        run_command(operation, limits=LIMITS, name="test.no_retry")
    assert attempts["count"] == 1


def test_uncertain_commit_is_reported_and_never_retried(
    runtime_session_factory: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = {"count": 0}
    original_commit = Session.commit

    def lost_commit(self: Session) -> None:
        raise OperationalError(
            "COMMIT", {}, Exception("server closed the connection"), connection_invalidated=True
        )

    def operation() -> None:
        attempts["count"] += 1
        with _boundary(runtime_session_factory).transaction() as session:
            session.execute(text("SELECT 1"))

    monkeypatch.setattr(Session, "commit", lost_commit)
    try:
        with pytest.raises(CommandOutcomeUnknown):
            run_command(operation, limits=LIMITS, name="test.uncertain")
    finally:
        monkeypatch.setattr(Session, "commit", original_commit)
    assert attempts["count"] == 1


def test_retryable_rollback_is_detected_from_the_server_sqlstate(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    with pytest.raises(RetryableCommandRollback) as raised:
        with _boundary(runtime_session_factory).transaction() as session:
            _raise_serialization_failure(session)
    assert raised.value.sqlstate == "40001"


# --- Authorization inside the command transaction -----------------------------------------


def test_authorization_is_reevaluated_after_the_gate(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import dependencies

    monkeypatch.setattr(dependencies, "get_settings", lambda: SimpleNamespace(auth_mode="keycloak"))
    read = lambda: snapshot_read_transaction(runtime_session_factory)  # noqa: E731
    before = ProfileService(read).get(graph.tenant_id, graph.ids["profile_id"])
    now = datetime.now(UTC)
    context = AuthorizedTenantContext(
        tenant_id=graph.tenant_id,
        membership=TenantMembership(
            uuid4(),
            graph.tenant_id,
            graph.actor_id,
            "catalog_editor",
            MembershipStatus.ACTIVE,
            now,
            now,
        ),  # fmt: skip
        permissions=frozenset({Permission.CATALOG_WRITE}),
    )
    authorize = commands.tenant_command_authorizer(context, Permission.CATALOG_WRITE)

    def suspend(release: threading.Event) -> None:
        # The route decision was taken earlier; membership is suspended under the gate.
        with _boundary(runtime_session_factory).transaction():
            with owner_session_factory.begin() as owner:
                owner.execute(
                    text(
                        "UPDATE tenant_memberships SET status = 'inactive' "
                        "WHERE tenant_id = :t AND user_id = :u"
                    ),
                    {"t": graph.tenant_id, "u": graph.actor_id},
                )
            assert release.wait(WAIT_SECONDS)

    def mutate() -> None:
        ProfileService(_boundary(runtime_session_factory, authorize=authorize)).update(
            graph.tenant_id,
            before.id,
            before.concurrency_version,
            "Denied",
            None,
            "d",
            list(before.imports),
        )

    _, waited = _run_two_ordered(suspend, mutate, owner_engine)
    with pytest.raises(CommandAuthorizationDenied):
        waited.result()
    after = ProfileService(read).get(graph.tenant_id, before.id)
    assert after.concurrency_version == before.concurrency_version


# --- Seeds --------------------------------------------------------------------------------


def test_ai_governance_seed_waits_for_the_shared_gate(
    runtime_session_factory: sessionmaker[Session], owner_engine: Engine
) -> None:
    missing = ROOT / "does-not-exist.json"

    def seed() -> None:
        with pytest.raises(ValueError, match="Tenant does not exist"):
            seed_ai_governance_demo(
                session_factory=runtime_session_factory,
                tenant_id=uuid4(),
                actor_id=uuid4(),
                catalog_path=missing,
                catalog_provenance_path=missing,
                eu_ai_act_catalog_path=missing,
                mapping_draft_path=missing,
            )

    run_behind_gate(owner_engine, owner_engine, seed)


def test_compose_seed_waits_for_the_shared_gate(
    owner_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = importlib.util.spec_from_file_location(
        "compose_seed_gate", ROOT / "infrastructure/docker/seed-demo-catalog.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(auth_mode="demo"))
    monkeypatch.setattr(module, "DEMO_TENANT_ID", uuid4())
    monkeypatch.setattr(module, "SEED_NAME", str(uuid4()))

    def seed() -> None:
        # Transitional owner credential (schema creation deferred to Package 2); rolled back.
        with owner_engine.connect() as connection:
            transaction = connection.begin()
            try:
                with pytest.raises(FileNotFoundError):
                    module.seed_catalog(connection, ROOT / "does-not-exist.json")
            finally:
                transaction.rollback()

    run_behind_gate(owner_engine, owner_engine, seed)


def test_seed_engine_main_takes_gate_before_business_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    source = (ROOT / "infrastructure/docker/seed-demo-catalog.py").read_text()
    main = source[source.index("def main()") :]
    assert main.index("configure_command_transaction") < main.index("acquire_installation_gate")
    assert main.index("acquire_installation_gate") < main.index("seed_catalog(")
