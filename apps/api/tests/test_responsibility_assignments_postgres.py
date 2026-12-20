# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c3 PostgreSQL evidence: stable responsibility assignment identity,
terminal removal tombstones, pre-activation decision state and migration safety
(ADR 0029 6 D1, 7, 9.8, 13.3).

Business operations run on ``oscal_runtime`` connections. Database invariants that the
runtime ACL already denies are demonstrated separately with the owner credential inside
transactions that are always rolled back. Migration rehearsals run in isolated, rolled-back
schemas.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from collaborative_oscal_oscal.catalog_index import canonical_json_sha256
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.application.implementations import (
    ImplementationService,
    InvalidImplementation,
    StaleImplementationUpdate,
)
from app.application.system_security_plans import SystemSecurityPlanService
from app.domain.implementations import (
    ImplementationInformation,
    ImplementationStatus,
    OscalImplementationStatus,
    Responsibility,
    ResponsibilityKind,
)
from app.persistence.database_roles import OWNER_ROLE, RUNTIME_ROLE
from app.persistence.identity import SQLMembershipRepository
from tests.runtime_workflow import RuntimeGraph, build_runtime_graph, runtime_actor
from tests.test_actor_identity_postgres import (
    _columns,
    _fingerprints,
    _isolated_schema,
    _populate_with_business_graph,
)
from tests.test_relational_integrity_postgres import _catalog

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

INTEGRITY_HEAD = "d9e2a6b4c1f8"
ASSIGNMENT_HEAD = "a7c3e9f1b5d2"
TABLE = "implementation_responsibilities"
CHECK_VIOLATION = "23514"
RESTRICT_VIOLATION = "23001"
FK_VIOLATION = "23503"
UNIQUE_VIOLATION = "23505"
INSUFFICIENT_PRIVILEGE = "42501"
FEATURE_NOT_SUPPORTED = "0A000"
ACTIVE_INDEX = "uq_implementation_responsibilities_active"
DECISION = "trg_implementation_responsibility_decision"
LIFECYCLE = "trg_implementation_responsibility_lifecycle"
DOCUMENT_TABLES = (
    "system_security_plan_versions",
    "assessment_plan_versions",
    "assessment_result_versions",
)


# --- Helpers ------------------------------------------------------------------------------


def _information(
    responsibilities: list[Responsibility], description: str = "Enforced."
) -> ImplementationInformation:
    return ImplementationInformation(
        description,
        ImplementationStatus.IN_PROGRESS,
        [],
        responsibilities,
        OscalImplementationStatus.IMPLEMENTED,
        None,
    )


@pytest.fixture
def graph(runtime_engine: Engine, owner_engine: Engine) -> RuntimeGraph:
    runtime = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    owner = sessionmaker(bind=owner_engine, expire_on_commit=False)
    result = build_runtime_graph(runtime, owner)
    result.ids["member_id"] = runtime_actor(runtime, owner, result.tenant_id).id
    return result


@pytest.fixture
def service(runtime_session_factory: sessionmaker[Session]) -> ImplementationService:
    return ImplementationService(lambda: runtime_session_factory.begin())


def _create(service: ImplementationService, graph: RuntimeGraph, items: list[Responsibility]):
    ids = graph.ids
    return service.create(
        graph.tenant_id,
        graph.actor_id,
        ids["catalog_id"],
        ids["revision_id"],
        ids["control"],
        None,
        None,
        _information(items),
    )


def _rows(engine: Engine, implementation_id: UUID) -> dict[UUID, tuple[Any, ...]]:
    """Every assignment row (active and removed), read back with the owner credential."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT id, kind, user_id, role, decision_state, removed_at "
                f"FROM {TABLE} WHERE implementation_id = :id"  # noqa: S608
            ),
            {"id": implementation_id},
        ).all()
    return {row.id: tuple(row)[1:] for row in rows}


def _active(rows: dict[UUID, tuple[Any, ...]]) -> dict[UUID, tuple[Any, ...]]:
    return {key: value for key, value in rows.items() if value[4] is None}


@contextmanager
def _transaction(engine: Engine, role: str) -> Iterator[Connection]:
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


# --- Service behaviour (runtime credential) -----------------------------------------------


def test_unchanged_and_reordered_assignments_keep_ids_without_any_write(
    graph: RuntimeGraph, service: ImplementationService, owner_engine: Engine
) -> None:
    owner = Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")
    team = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")
    created = _create(service, graph, [owner, team])
    before = _rows(owner_engine, created.id)
    assert len(before) == 2

    same = service.update(
        graph.tenant_id,
        graph.actor_id,
        created.id,
        expected_version=created.concurrency_version,
        information=_information([team, owner]),
    )

    assert same.concurrency_version == created.concurrency_version
    assert _rows(owner_engine, created.id) == before


def test_named_assignments_start_pending_and_role_only_ones_carry_no_decision(
    graph: RuntimeGraph, service: ImplementationService, owner_engine: Engine
) -> None:
    created = _create(
        service,
        graph,
        [
            # Self-assignment is also pending before the Package 2 activation.
            Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner"),
            Responsibility(ResponsibilityKind.RESPONSIBLE, graph.ids["member_id"], "Operator"),
            Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team"),
        ],
    )
    states = {row[0]: row[3] for row in _rows(owner_engine, created.id).values()}
    assert states == {"accountable": "pending", "responsible": "pending", "participant": None}


def test_removal_is_a_terminal_tombstone_and_readding_creates_a_new_assignment(
    graph: RuntimeGraph, service: ImplementationService, owner_engine: Engine
) -> None:
    owner = Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")
    team = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")
    created = _create(service, graph, [owner, team])
    original = _rows(owner_engine, created.id)
    team_id = next(key for key, value in original.items() if value[2] == "Security team")

    removed = service.update(
        graph.tenant_id,
        graph.actor_id,
        created.id,
        expected_version=created.concurrency_version,
        information=_information([owner]),
    )

    assert removed.concurrency_version == created.concurrency_version + 1
    assert removed.responsibilities == [owner]
    assert service.get(graph.tenant_id, created.id).responsibilities == [owner]
    after_removal = _rows(owner_engine, created.id)
    assert set(after_removal) == set(original)
    assert after_removal[team_id][:4] == original[team_id][:4]
    assert after_removal[team_id][4] is not None
    assert _active(after_removal) == {k: v for k, v in original.items() if k != team_id}

    readded = service.update(
        graph.tenant_id,
        graph.actor_id,
        created.id,
        expected_version=removed.concurrency_version,
        information=_information([owner, team]),
    )

    assert readded.concurrency_version == removed.concurrency_version + 1
    final = _rows(owner_engine, created.id)
    assert len(final) == 3
    assert final[team_id] == after_removal[team_id]
    (new_id,) = set(_active(final)) - set(original)
    assert new_id != team_id
    assert final[new_id][:4] == original[team_id][:4]


def test_attribute_change_retires_the_old_id_and_advances_the_token_once(
    graph: RuntimeGraph, service: ImplementationService, owner_engine: Engine
) -> None:
    owner = Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")
    team = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")
    created = _create(service, graph, [owner, team])
    original = _rows(owner_engine, created.id)
    owner_id = next(key for key, value in original.items() if value[2] == "Owner")

    changed = service.update(
        graph.tenant_id,
        graph.actor_id,
        created.id,
        expected_version=created.concurrency_version,
        information=_information(
            [
                team,
                Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.ids["member_id"], "Owner"),
                Responsibility(ResponsibilityKind.RESPONSIBLE, None, "Operations"),
            ]
        ),
    )

    assert changed.concurrency_version == created.concurrency_version + 1
    final = _rows(owner_engine, created.id)
    assert final[owner_id][:4] == original[owner_id][:4]
    assert final[owner_id][4] is not None
    assert len(_active(final)) == 3
    team_id = next(key for key, value in original.items() if value[2] == "Security team")
    assert final[team_id] == original[team_id]


@pytest.mark.parametrize(
    "duplicate",
    [
        Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team"),
        Responsibility(ResponsibilityKind.ACCOUNTABLE, None, "Owner"),
    ],
)
def test_duplicate_assignments_are_rejected_without_effects(
    duplicate: Responsibility,
    graph: RuntimeGraph,
    service: ImplementationService,
    owner_engine: Engine,
) -> None:
    with pytest.raises(InvalidImplementation, match="unique"):
        _create(service, graph, [duplicate, duplicate])
    created = _create(service, graph, [duplicate])
    before = _rows(owner_engine, created.id)
    with pytest.raises(InvalidImplementation, match="unique"):
        service.update(
            graph.tenant_id,
            graph.actor_id,
            created.id,
            expected_version=created.concurrency_version,
            information=_information([duplicate, duplicate], "Changed."),
        )
    assert _rows(owner_engine, created.id) == before
    assert service.get(graph.tenant_id, created.id).concurrency_version == (
        created.concurrency_version
    )


def test_stale_update_changes_no_assignment(
    graph: RuntimeGraph, service: ImplementationService, owner_engine: Engine
) -> None:
    owner = Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")
    created = _create(service, graph, [owner])
    before = _rows(owner_engine, created.id)
    with pytest.raises(StaleImplementationUpdate):
        service.update(
            graph.tenant_id,
            graph.actor_id,
            created.id,
            expected_version=created.concurrency_version + 1,
            information=_information([]),
        )
    assert _rows(owner_engine, created.id) == before


# --- Runtime privileges -------------------------------------------------------------------


def test_runtime_can_only_insert_identity_and_tombstone(
    graph: RuntimeGraph, runtime_engine: Engine
) -> None:
    implementation_id = graph.ids["implementation_id"]
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        row_id: UUID = connection.execute(
            text(f"SELECT id FROM {TABLE} WHERE implementation_id = :id"),  # noqa: S608
            {"id": implementation_id},
        ).scalar_one()
        for sql in (
            f"DELETE FROM {TABLE} WHERE id = :id",
            f"UPDATE {TABLE} SET role = 'Changed' WHERE id = :id",
            f"UPDATE {TABLE} SET decision_state = 'confirmed' WHERE id = :id",
            f"UPDATE {TABLE} SET user_id = NULL WHERE id = :id",
            f"TRUNCATE {TABLE}",
        ):
            assert _rejected(connection, sql, id=row_id)[0] == INSUFFICIENT_PRIVILEGE, sql
        for column, value in (("decision_state", "'pending'"), ("removed_at", "NULL")):
            sql = (
                f"INSERT INTO {TABLE} (id, tenant_id, implementation_id, kind, role, "
                f"{column}) VALUES (gen_random_uuid(), :tenant, :impl, 'participant', "
                f"'Probe', {value})"
            )
            assert (
                _rejected(connection, sql, tenant=graph.tenant_id, impl=implementation_id)[0]
                == INSUFFICIENT_PRIVILEGE
            ), column
        _accepted(connection, f"UPDATE {TABLE} SET removed_at = now() WHERE id = :id", id=row_id)


# --- Database invariants (every role; owner shown inside rolled-back transactions) --------


def test_lifecycle_trigger_holds_for_the_owner(
    graph: RuntimeGraph, service: ImplementationService, owner_engine: Engine
) -> None:
    # An implementation not bound to any SSP, so only the assignment FK can restrict deletion.
    implementation_id = _create(
        service,
        graph,
        [Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")],
    ).id
    member_id = graph.ids["member_id"]
    insert = (
        f"INSERT INTO {TABLE} (id, tenant_id, implementation_id, kind, user_id, role, "
        "decision_state, removed_at) VALUES (gen_random_uuid(), :tenant, :impl, "
        "'responsible', :user, 'Probe', :state, :removed)"
    )
    params = {"tenant": graph.tenant_id, "impl": implementation_id, "user": member_id}
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        row_id: UUID = connection.execute(
            text(f"SELECT id FROM {TABLE} WHERE implementation_id = :id"),  # noqa: S608
            {"id": implementation_id},
        ).scalar_one()
        identity = "trg_implementation_responsibility_identity"
        for assignment in (
            "id = gen_random_uuid()",
            "kind = 'participant'",
            "role = 'Changed'",
            "user_id = NULL, decision_state = NULL",
            f"user_id = '{member_id}'",
        ):
            assert _rejected(
                connection, f"UPDATE {TABLE} SET {assignment} WHERE id = :id", id=row_id
            ) == (CHECK_VIOLATION, identity), assignment
        decision = "trg_implementation_responsibility_decision"
        for state in ("confirmed", "declined"):
            assert _rejected(
                connection,
                f"UPDATE {TABLE} SET decision_state = :s WHERE id = :id",
                s=state,
                id=row_id,
            ) == (CHECK_VIOLATION, decision)
            assert _rejected(connection, insert, **params, state=state, removed=None) == (
                CHECK_VIOLATION,
                decision,
            )
        lifecycle = "trg_implementation_responsibility_lifecycle"
        assert _rejected(connection, insert, **params, state=None, removed="2020-01-01Z") == (
            CHECK_VIOLATION,
            lifecycle,
        )
        assert _rejected(
            connection,
            f"UPDATE {TABLE} SET removed_at = now() - interval '1 day' WHERE id = :id",
            id=row_id,
        ) == (CHECK_VIOLATION, lifecycle)
        retained = "trg_implementation_responsibility_retained"
        assert _rejected(connection, f"DELETE FROM {TABLE} WHERE id = :id", id=row_id) == (
            RESTRICT_VIOLATION,
            retained,
        )
        # 29.1c4a: participation_events references this table, so a plain TRUNCATE is
        # refused by PostgreSQL's FK check (0A000) before any trigger; TRUNCATE ... CASCADE
        # reaches the retention triggers and is refused as well.
        assert _rejected(connection, f"TRUNCATE {TABLE}")[0] == FEATURE_NOT_SUPPORTED
        assert _rejected(connection, f"TRUNCATE {TABLE} CASCADE")[0] == RESTRICT_VIOLATION
        assert _rejected(
            connection, "DELETE FROM control_implementations WHERE id = :id", id=implementation_id
        ) == (FK_VIOLATION, "fk_responsibilities_implementation")

        # The database supplies 'pending' for a named insert without a decision.
        _accepted(connection, insert, **params, state=None, removed=None)
        # Removal: NULL -> transaction time once; afterwards the row is terminal.
        connection.execute(
            text(f"UPDATE {TABLE} SET removed_at = now() WHERE id = :id"), {"id": row_id}
        )
        for assignment in ("removed_at = NULL", "decision_state = 'confirmed'"):
            assert _rejected(
                connection, f"UPDATE {TABLE} SET {assignment} WHERE id = :id", id=row_id
            ) == (CHECK_VIOLATION, lifecycle), assignment
        assert _rejected(connection, f"DELETE FROM {TABLE} WHERE id = :id", id=row_id) == (
            RESTRICT_VIOLATION,
            retained,
        )


def test_active_uniqueness_treats_missing_assignees_as_equal_and_ignores_tombstones(
    graph: RuntimeGraph, owner_engine: Engine
) -> None:
    insert = (
        f"INSERT INTO {TABLE} (id, tenant_id, implementation_id, kind, user_id, role) "
        "VALUES (:id, :tenant, :impl, 'participant', NULL, 'Security team')"
    )
    params = {"tenant": graph.tenant_id, "impl": graph.ids["implementation_id"]}
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        first = uuid4()
        connection.execute(text(insert), {**params, "id": first})
        assert _rejected(connection, insert, **params, id=uuid4()) == (
            UNIQUE_VIOLATION,
            ACTIVE_INDEX,
        )
        connection.execute(
            text(f"UPDATE {TABLE} SET removed_at = now() WHERE id = :id"), {"id": first}
        )
        _accepted(connection, insert, **params, id=uuid4())


# --- Pre-activation decision contract (every role) ----------------------------------------


def test_no_role_can_record_a_decision_before_activation(
    graph: RuntimeGraph,
    service: ImplementationService,
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    created = _create(
        service,
        graph,
        [
            Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner"),  # self
            Responsibility(ResponsibilityKind.RESPONSIBLE, graph.ids["member_id"], "Operator"),
            Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team"),
        ],
    )
    before = _rows(owner_engine, created.id)
    assert sorted((value[1] is None, value[3]) for value in before.values()) == [
        (False, "pending"),
        (False, "pending"),
        (True, None),
    ]
    insert = (
        f"INSERT INTO {TABLE} (id, tenant_id, implementation_id, kind, user_id, role, "
        "decision_state) VALUES (gen_random_uuid(), :tenant, :impl, 'responsible', :user, "
        "'Probe', :state)"
    )
    params = {"tenant": graph.tenant_id, "impl": created.id}
    update = f"UPDATE {TABLE} SET decision_state = :state WHERE id = :id"
    for state in ("confirmed", "declined"):
        with _transaction(owner_engine, OWNER_ROLE) as connection:
            for row_id in before:
                assert _rejected(connection, update, state=state, id=row_id) == (
                    CHECK_VIOLATION,
                    DECISION,
                ), (state, before[row_id])
            for user, constraint in (
                (graph.actor_id, DECISION),
                (graph.ids["member_id"], DECISION),
                (None, "ck_responsibilities_decision_shape"),
            ):
                assert _rejected(connection, insert, **params, user=user, state=state) == (
                    CHECK_VIOLATION,
                    constraint,
                ), (state, user)
        with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
            for row_id in before:
                assert _rejected(connection, update, state=state, id=row_id)[0] == (
                    INSUFFICIENT_PRIVILEGE
                )
            assert (
                _rejected(connection, insert, **params, user=graph.actor_id, state=state)[0]
                == INSUFFICIENT_PRIVILEGE
            )
    assert _rows(owner_engine, created.id) == before


# --- Membership lifecycle (runtime credential) --------------------------------------------


def _set_membership(engine: Engine, tenant_id: UUID, user_id: UUID, status: str) -> None:
    with sessionmaker(bind=engine, expire_on_commit=False).begin() as session:
        SQLMembershipRepository(session).assign(
            tenant_id=tenant_id, user_id=user_id, role="catalog_editor", status=status
        )


def test_inactive_assignee_membership_lifecycle(
    graph: RuntimeGraph, service: ImplementationService, owner_engine: Engine
) -> None:
    member = graph.ids["member_id"]
    owner = Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")
    operator = Responsibility(ResponsibilityKind.RESPONSIBLE, member, "Operator")
    created = _create(service, graph, [owner, operator])
    original = _rows(owner_engine, created.id)
    operator_id = next(key for key, value in original.items() if value[2] == "Operator")
    _set_membership(owner_engine, graph.tenant_id, member, "inactive")

    # 1. An unchanged inactive assignee does not block an unrelated edit.
    edited = service.update(
        graph.tenant_id,
        graph.actor_id,
        created.id,
        expected_version=created.concurrency_version,
        information=_information([operator, owner], "Unrelated edit."),
    )
    assert edited.concurrency_version == created.concurrency_version + 1
    assert _rows(owner_engine, created.id) == original

    # 2. Newly assigning the inactive person (any new logical assignment) is rejected.
    reviewer = Responsibility(ResponsibilityKind.PARTICIPANT, member, "Reviewer")
    with pytest.raises(InvalidImplementation, match="active tenant members"):
        service.update(
            graph.tenant_id,
            graph.actor_id,
            created.id,
            expected_version=edited.concurrency_version,
            information=_information([owner, operator, reviewer], "Unrelated edit."),
        )
    with pytest.raises(InvalidImplementation, match="active tenant members"):
        _create(service, graph, [reviewer])
    assert _rows(owner_engine, created.id) == original
    assert service.get(graph.tenant_id, created.id).concurrency_version == (
        edited.concurrency_version
    )

    # 3. Removing the inactive assignee remains possible (terminal tombstone).
    removed = service.update(
        graph.tenant_id,
        graph.actor_id,
        created.id,
        expected_version=edited.concurrency_version,
        information=_information([owner], "Unrelated edit."),
    )
    after_removal = _rows(owner_engine, created.id)
    assert after_removal[operator_id][:4] == original[operator_id][:4]
    assert after_removal[operator_id][4] is not None

    # 4. Reassigning that person requires active membership and yields a fresh ID.
    with pytest.raises(InvalidImplementation, match="active tenant members"):
        service.update(
            graph.tenant_id,
            graph.actor_id,
            created.id,
            expected_version=removed.concurrency_version,
            information=_information([owner, operator], "Unrelated edit."),
        )
    assert _rows(owner_engine, created.id) == after_removal
    _set_membership(owner_engine, graph.tenant_id, member, "active")
    reassigned = service.update(
        graph.tenant_id,
        graph.actor_id,
        created.id,
        expected_version=removed.concurrency_version,
        information=_information([owner, operator], "Unrelated edit."),
    )
    assert reassigned.concurrency_version == removed.concurrency_version + 1
    final = _rows(owner_engine, created.id)
    (new_id,) = set(final) - set(after_removal)
    assert new_id != operator_id
    assert final[new_id] == (*original[operator_id][:4], None)
    assert final[operator_id] == after_removal[operator_id]


# --- OSCAL interoperability (runtime credential) ------------------------------------------


def _tenant_documents(engine: Engine, tenant_id: UUID) -> dict[str, list[tuple[str, str, str]]]:
    with engine.connect() as connection:
        return {
            table: [
                (str(row.id), row.content_sha256, canonical_json_sha256(row.document))
                for row in connection.execute(
                    text(
                        f"SELECT id, content_sha256, document FROM {table} "  # noqa: S608
                        "WHERE tenant_id = :tenant ORDER BY id"
                    ),
                    {"tenant": tenant_id},
                )
            ]
            for table in DOCUMENT_TABLES
        }


def test_removed_assignments_leave_reads_diagnostics_and_oscal_documents_untouched(
    graph: RuntimeGraph,
    service: ImplementationService,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    ssp = SystemSecurityPlanService(lambda: runtime_session_factory.begin())
    tenant, plan_id = graph.tenant_id, graph.ids["ssp_id"]
    implementation_id = graph.ids["implementation_id"]
    historical_version_id = graph.ids["ssp_version_id"]
    documents = _tenant_documents(owner_engine, tenant)
    assert documents["system_security_plan_versions"]
    assert documents["assessment_plan_versions"]
    exported = ssp.export_version(tenant, plan_id, historical_version_id)

    def omitted() -> list[str]:
        return [
            item["message"]
            for item in ssp.validate_plan(tenant, plan_id)["diagnostics"]
            if item["code"] == "responsibilities_omitted"
        ]

    def listed() -> list[list[Responsibility]]:
        page = service.list(
            tenant, profile_id=None, organization_id=None, tenant_scope=True, limit=100, offset=0
        )
        return [item.responsibilities for item in page.items if item.id == implementation_id]

    current = service.get(tenant, implementation_id)
    (owner,) = current.responsibilities
    assert [message[:15] for message in omitted()] == ["1 operational r"]
    probes = [
        Responsibility(ResponsibilityKind.PARTICIPANT, None, "Probe role-only team"),
        Responsibility(ResponsibilityKind.RESPONSIBLE, graph.ids["member_id"], "Probe operator"),
    ]
    grown = service.update(
        tenant,
        graph.actor_id,
        implementation_id,
        expected_version=current.concurrency_version,
        information=_information([owner, *probes], "Probe description."),
    )
    assert [message[:15] for message in omitted()] == ["3 operational r"]

    cleared = service.update(
        tenant,
        graph.actor_id,
        implementation_id,
        expected_version=grown.concurrency_version,
        information=_information([], "Probe description cleared."),
    )
    rows = _rows(owner_engine, implementation_id)
    assert len(rows) == 3 and not _active(rows)  # three retained tombstones ...
    assert omitted() == []  # ... trigger no diagnostic
    assert cleared.responsibilities == []
    assert service.get(tenant, implementation_id).responsibilities == []
    assert listed() == [[]]

    readded = service.update(
        tenant,
        graph.actor_id,
        implementation_id,
        expected_version=cleared.concurrency_version,
        information=_information([probes[0]], "Probe description re-added."),
    )
    assert readded.responsibilities == [probes[0]]
    assert listed() == [[probes[0]]]
    # Four rows, three of them tombstones: only the active one is counted.
    assert len(_rows(owner_engine, implementation_id)) == 4
    assert [message[:15] for message in omitted()] == ["1 operational r"]

    # Historical OSCAL documents and their canonical hashes are unchanged.
    assert _tenant_documents(owner_engine, tenant) == documents
    assert ssp.export_version(tenant, plan_id, historical_version_id) == exported

    # A new SSP version carries no assignment IDs, tombstones or decision states.
    version = ssp.create_version(
        tenant,
        graph.actor_id,
        plan_id,
        expected_version=ssp.get_plan(tenant, plan_id)["concurrency_version"],
    )
    assert version["created"]
    assert [
        item["message"][:15]
        for item in version["diagnostics"]
        if item["code"] == "responsibilities_omitted"
    ] == ["1 operational r"]
    serialized = json.dumps(ssp.export_version(tenant, plan_id, version["id"]))
    assert "Probe description re-added." in serialized
    forbidden = [
        *(str(row_id) for row_id in _rows(owner_engine, implementation_id)),
        "decision_state",
        "decision-state",
        "removed_at",
        "removed-at",
        "pending",
        "Probe role-only team",
        "Probe operator",
    ]
    assert [item for item in forbidden if item in serialized] == []
    after = _tenant_documents(owner_engine, tenant)
    for table, entries in documents.items():
        assert set(entries) <= set(after[table]), table


# --- Transactions and concurrency (real PostgreSQL sessions) ------------------------------


def _backend_pid(target: Session | Connection) -> int:
    return int(target.execute(text("SELECT pg_backend_pid()")).scalar_one())


def _wait_until_blocked(observer: Engine, blocker: int, blocked: int | None = None) -> int:
    """Concurrent-session evidence: a backend (``blocked``, or any backend if ``None``) waits
    on a lock held by backend ``blocker``. Returns the blocked backend PID."""
    with observer.connect() as connection:
        for _ in range(500):
            waiting = connection.execute(
                text(
                    "SELECT pid FROM pg_stat_activity "
                    "WHERE :blocker = ANY(pg_blocking_pids(pid)) "
                    "AND (CAST(:blocked AS integer) IS NULL OR pid = CAST(:blocked AS integer))"
                ),
                {"blocker": blocker, "blocked": blocked},
            ).first()
            if waiting is not None:
                return int(waiting.pid)
            # pg_stat_activity is a per-transaction snapshot: end it before polling again.
            connection.commit()
            connection.execute(text("SELECT pg_sleep(0.02)"))
            connection.commit()
    pytest.fail(f"no backend was observed blocked by {blocker}")


def test_concurrent_conflicting_updates_serialize_without_lost_or_duplicate_assignments(
    graph: RuntimeGraph,
    service: ImplementationService,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    """Two runtime sessions update the same implementation from the same token. The winner
    holds its transaction open after its writes; the loser is observed blocked, then fails
    stale without any effect once the winner commits."""
    owner = Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")
    team = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")
    created = _create(service, graph, [owner, team])
    original = _rows(owner_engine, created.id)
    owner_id = next(key for key, value in original.items() if value[2] == "Owner")
    team_id = next(key for key, value in original.items() if value[2] == "Security team")
    pids: dict[str, int] = {}
    holding, release = threading.Event(), threading.Event()

    @contextmanager
    def winner_scope() -> Iterator[Session]:
        with runtime_session_factory.begin() as session:
            yield session
            # The command body ran under the gate; its writes are flushed but uncommitted.
            pids["winner"] = _backend_pid(session)
            holding.set()
            assert release.wait(30)

    operations = Responsibility(ResponsibilityKind.RESPONSIBLE, None, "Operations")
    auditors = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Auditors")
    expected = created.concurrency_version
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(
            ImplementationService(winner_scope).update,
            graph.tenant_id,
            graph.actor_id,
            created.id,
            expected_version=expected,
            information=_information([owner, operations]),
        )
        assert holding.wait(30)
        second = executor.submit(
            service.update,
            graph.tenant_id,
            graph.actor_id,
            created.id,
            expected_version=expected,
            information=_information([team, auditors]),
        )
        try:
            _wait_until_blocked(owner_engine, pids["winner"])
        finally:
            release.set()
        won = first.result(timeout=30)
        with pytest.raises(StaleImplementationUpdate):
            second.result(timeout=30)

    assert won.concurrency_version == expected + 1
    assert service.get(graph.tenant_id, created.id).concurrency_version == expected + 1
    final = _rows(owner_engine, created.id)
    assert len(final) == 3  # nothing from the loser was written
    assert final[owner_id] == original[owner_id]  # no accidental tombstone
    assert final[team_id][4] is not None
    assert sorted(value[2] for value in _active(final).values()) == ["Operations", "Owner"]


def test_concurrent_raw_writers_cannot_duplicate_or_double_tombstone(
    graph: RuntimeGraph, runtime_engine: Engine, owner_engine: Engine
) -> None:
    """Database-level evidence independent of the cooperative installation gate."""
    implementation_id = graph.ids["implementation_id"]
    insert = text(
        f"INSERT INTO {TABLE} (id, tenant_id, implementation_id, kind, user_id, role) "  # noqa: S608
        "VALUES (:id, :tenant, :impl, 'participant', NULL, 'Concurrent team')"
    )
    tombstone = text(f"UPDATE {TABLE} SET removed_at = now() WHERE id = :id")  # noqa: S608
    winner_id = uuid4()
    with runtime_engine.connect() as first, runtime_engine.connect() as second:
        pids = {"first": _backend_pid(first), "second": _backend_pid(second)}
        first.commit()
        second.commit()
        params = {"tenant": graph.tenant_id, "impl": implementation_id}
        with ThreadPoolExecutor(max_workers=1) as executor:
            # Same logical role-only assignment inserted concurrently.
            first.execute(insert, {**params, "id": winner_id})
            pending = executor.submit(second.execute, insert, {**params, "id": uuid4()})
            _wait_until_blocked(owner_engine, pids["first"], pids["second"])
            first.commit()
            with pytest.raises(IntegrityError) as duplicate:
                pending.result(timeout=30)
            second.rollback()
            assert duplicate.value.orig.diag.constraint_name == ACTIVE_INDEX  # type: ignore[union-attr]

            # The same assignment tombstoned concurrently: exactly one removal succeeds.
            first.execute(tombstone, {"id": winner_id})
            pending = executor.submit(second.execute, tombstone, {"id": winner_id})
            _wait_until_blocked(owner_engine, pids["first"], pids["second"])
            first.commit()
            with pytest.raises(DBAPIError) as double:
                pending.result(timeout=30)
            second.rollback()
            assert (
                double.value.orig.sqlstate,  # type: ignore[union-attr]
                double.value.orig.diag.constraint_name,  # type: ignore[union-attr]
            ) == (CHECK_VIOLATION, LIFECYCLE)
    rows = _rows(owner_engine, implementation_id)
    concurrent = {key: value for key, value in rows.items() if value[2] == "Concurrent team"}
    assert list(concurrent) == [winner_id]
    assert concurrent[winner_id][4] is not None


def test_failure_between_tombstone_and_insert_rolls_back_the_whole_command(
    graph: RuntimeGraph,
    service: ImplementationService,
    runtime_engine: Engine,
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = Responsibility(ResponsibilityKind.ACCOUNTABLE, graph.actor_id, "Owner")
    team = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")
    created = _create(service, graph, [owner, team])
    before = _rows(owner_engine, created.id)
    save = ImplementationService._save_responsibilities

    def flush_tombstones_then_insert(session: Session, record: Any, items: Any) -> None:
        session.flush()  # tombstone UPDATE and token increment reach the database first
        save(session, record, items)

    monkeypatch.setattr(
        ImplementationService,
        "_save_responsibilities",
        staticmethod(flush_tombstones_then_insert),
    )
    # A non-member assignee passes the (bypassed) service check so the database FK rejects
    # the INSERT that follows the already executed tombstone.
    monkeypatch.setattr(
        ImplementationService, "_validate_responsibilities", staticmethod(lambda *_: None)
    )
    statements: list[str] = []

    def record(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        statements.append(statement.lstrip())

    event.listen(runtime_engine, "before_cursor_execute", record)
    try:
        with pytest.raises(IntegrityError) as error:
            service.update(
                graph.tenant_id,
                graph.actor_id,
                created.id,
                expected_version=created.concurrency_version,
                information=_information(
                    [owner, Responsibility(ResponsibilityKind.RESPONSIBLE, uuid4(), "Stranger")],
                    "Changed.",
                ),
            )
    finally:
        event.remove(runtime_engine, "before_cursor_execute", record)

    assert error.value.orig.sqlstate == FK_VIOLATION  # type: ignore[union-attr]
    removal = [
        index
        for index, sql in enumerate(statements)
        if sql.startswith(f"UPDATE {TABLE}") and "removed_at" in sql
    ]
    insertion = [i for i, sql in enumerate(statements) if sql.startswith(f"INSERT INTO {TABLE}")]
    assert removal and insertion and removal[0] < insertion[0]
    assert _rows(owner_engine, created.id) == before
    current = service.get(graph.tenant_id, created.id)
    assert current.concurrency_version == created.concurrency_version
    assert current.description == created.description


# --- Migration rehearsal ------------------------------------------------------------------


def _populate(connection: Connection, monkeypatch: pytest.MonkeyPatch, config: Any) -> UUID:
    """Populate at head, add a role-only assignment, return to the exact 29.1c2 schema."""
    command.upgrade(config, "head")
    graph = _populate_with_business_graph(connection, monkeypatch)
    joined = sessionmaker(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )
    service = ImplementationService(lambda: joined.begin())
    current = service.get(graph.tenant_id, graph.ids["implementation_id"])
    service.update(
        graph.tenant_id,
        graph.actor_id,
        current.id,
        expected_version=current.concurrency_version,
        information=_information(
            [
                *current.responsibilities,
                Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team"),
            ]
        ),
    )
    command.downgrade(config, INTEGRITY_HEAD)
    return current.id


def test_upgrade_preserves_assignments_and_classifies_named_ones_pending(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        _populate(connection, monkeypatch, config)
        legacy_columns = _columns(connection, schema)
        assert "removed_at" not in legacy_columns[TABLE]
        before = _fingerprints(connection, schema, legacy_columns)
        assert before[TABLE][0] >= 2

        command.upgrade(config, ASSIGNMENT_HEAD)

        assert _fingerprints(connection, schema, legacy_columns) == before
        classified = connection.execute(
            text(
                f"SELECT user_id IS NULL, decision_state, removed_at IS NULL, count(*) "  # noqa: S608
                f"FROM {TABLE} GROUP BY 1, 2, 3 ORDER BY 1"
            )
        ).all()
        assert [tuple(row)[:3] for row in classified] == [
            (False, "pending", True),
            (True, None, True),
        ]


def test_preflight_rejects_duplicate_role_only_assignments_without_repair(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        _populate(connection, monkeypatch, config)
        # The 29.1c2 unique constraint treats NULL assignees as distinct.
        duplicate = uuid4()
        connection.execute(
            text(
                f"INSERT INTO {TABLE} (id, tenant_id, implementation_id, kind, user_id, role) "  # noqa: S608
                f"SELECT :id, tenant_id, implementation_id, kind, user_id, role FROM {TABLE} "
                "WHERE user_id IS NULL LIMIT 1"
            ),
            {"id": duplicate},
        )
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)

        with pytest.raises(Exception, match="Responsibility assignment preflight failed") as error:
            command.upgrade(config, ASSIGNMENT_HEAD)

        message = str(error.value)
        assert "duplicate_logical_assignment" in message
        assert str(duplicate) in message
        assert "nothing was" in message and "Security team" not in message
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            INTEGRITY_HEAD
        )
        assert _columns(connection, schema) == columns
        assert _fingerprints(connection, schema, columns) == before


def test_preflight_reports_missing_prerequisites(db_engine: Engine) -> None:
    with _isolated_schema(db_engine) as (connection, config, _schema):
        command.upgrade(config, INTEGRITY_HEAD)
        connection.exec_driver_sql(
            f"ALTER TABLE {TABLE} DROP CONSTRAINT uq_implementation_responsibility"
        )
        with pytest.raises(Exception, match=r"\[schema\].*uq_implementation_responsibility"):
            command.upgrade(config, ASSIGNMENT_HEAD)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            INTEGRITY_HEAD
        )


def test_downgrade_refuses_to_discard_removed_assignments(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        implementation_id = _populate(connection, monkeypatch, config)
        command.upgrade(config, ASSIGNMENT_HEAD)
        connection.execute(
            text(
                f"UPDATE {TABLE} SET removed_at = now() "  # noqa: S608
                "WHERE implementation_id = :id AND user_id IS NULL"
            ),
            {"id": implementation_id},
        )
        with pytest.raises(Exception, match="Refusing to drop retained responsibility"):
            command.downgrade(config, INTEGRITY_HEAD)
        assert "removed_at" in _columns(connection, schema)[TABLE]
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            ASSIGNMENT_HEAD
        )


def test_downgrade_reproduces_the_exact_29_1c2_schema(db_engine: Engine) -> None:
    """Rehearsals that populate at head and downgrade start from a schema identical to a
    fresh d9e2a6b4c1f8 installation, so they exercise the actual historical upgrade path."""
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, INTEGRITY_HEAD)
        fresh = _catalog(connection, schema)
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, "head")
        command.downgrade(config, INTEGRITY_HEAD)
        downgraded = _catalog(connection, schema)
    assert all(fresh.values())
    assert downgraded == fresh
