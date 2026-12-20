# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c4a correction pass: Product Owner decisions A and B (migration c6d4a8e2f0b1).

Decision B — every control implementation is created unbound; the System/component binding
is a later write-once NULL->value transition. Two independent layers are verified
separately:

* **Privilege denial** (``42501``, no constraint name): the runtime role has no INSERT
  privilege on ``system_id``/``system_component_id`` (nor ``provenance_complete``) — even an
  explicit NULL is refused, independently of any trigger.
* **Trigger enforcement** (``23514``, ``trg_implementation_created_unbound``): a role that holds
  the column privileges (the owner) still cannot create a bound implementation.

Decision A (unique changed columns) is covered by the per-element cases of
``test_participation_journal_integrity_postgres.py``; its migration preflight is covered here.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.application.implementations import ImplementationService
from app.application.system_security_plans import SystemSecurityPlanService
from app.domain.implementations import Responsibility, ResponsibilityKind
from app.persistence.database_roles import OWNER_ROLE, RUNTIME_ROLE
from app.persistence.models import ControlImplementationRecord
from tests.runtime_workflow import RuntimeGraph, build_runtime_graph
from tests.test_actor_identity_postgres import _columns, _fingerprints, _isolated_schema
from tests.test_participation_journal_integrity_postgres import _plant
from tests.test_participation_journal_postgres import (
    EVENTS,
    INTEGRITY_HEAD,
    JOURNAL_HEAD,
    _information,
    _populate,
    _xmins,
)
from tests.test_relational_integrity_postgres import (
    _document_hashes,
    _rejected,
    _transaction,
)

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

CHECK_VIOLATION = "23514"
INSUFFICIENT_PRIVILEGE = "42501"
CREATED_UNBOUND = "trg_implementation_created_unbound"
BINDING_TRIGGER = "trg_implementation_binding_write_once"
IMPLEMENTATIONS = "control_implementations"

# Copies the non-binding columns of an existing implementation; {extra}/{value} optionally
# add one explicitly supplied column.
COPY = (
    "INSERT INTO control_implementations (id, tenant_id, catalog_id, revision_id, "
    "oscal_control_id, description, status, evidence_references, created_by, updated_by, "
    "created_at, updated_at, concurrency_version{extra}) SELECT CAST(:new AS uuid), tenant_id, "
    "catalog_id, revision_id, oscal_control_id, 'Copied implementation.', status, "
    "evidence_references, created_by, updated_by, now(), now(), 1{value} "
    "FROM control_implementations WHERE id = :source"
)


def _copy(extra: dict[str, str] | None = None) -> str:
    if not extra:
        return COPY.format(extra="", value="")
    return COPY.format(
        extra="".join(f", {column}" for column in extra),
        value="".join(f", {value}" for value in extra.values()),
    )


@pytest.fixture
def graph(runtime_engine: Engine, owner_engine: Engine) -> RuntimeGraph:
    runtime = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    owner = sessionmaker(bind=owner_engine, expire_on_commit=False)
    return build_runtime_graph(runtime, owner)


def _create(runtime: sessionmaker[Session], graph: RuntimeGraph, description: str) -> Any:
    ids = graph.ids
    return ImplementationService(lambda: runtime.begin()).create(
        graph.tenant_id,
        graph.actor_id,
        ids["catalog_id"],
        ids["revision_id"],
        ids["control"],
        None,
        None,
        _information(
            [Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")], description
        ),
    )


def _binding(engine: Engine, implementation_id: UUID) -> tuple[Any, ...] | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT system_id, system_component_id, provenance_complete, concurrency_version "
                "FROM control_implementations WHERE id = :i"
            ),
            {"i": implementation_id},
        ).one_or_none()
    return None if row is None else tuple(row)


def _count(engine: Engine, sql: str, **params: object) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text(sql), params).scalar_one())


@contextmanager
def _captured_inserts(engine: Engine) -> Iterator[list[str]]:
    statements: list[str] = []

    def capture(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        if statement.lstrip().upper().startswith(f"INSERT INTO {IMPLEMENTATIONS.upper()}"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def _component(runtime: sessionmaker[Session], graph: RuntimeGraph) -> UUID:
    return SystemSecurityPlanService(lambda: runtime.begin()).create_component(
        graph.tenant_id,
        graph.actor_id,
        graph.ids["system_id"],
        component_type="service",
        title=f"Unbound-creation probe {uuid4().hex[:6]}",
        description="Probe component.",
        purpose=None,
        status="operational",
        status_remarks=None,
    )["id"]


# --- Runtime creation (ORM compatibility) ---------------------------------------------------


def test_runtime_service_creates_unbound_without_rendering_protected_columns(
    graph: RuntimeGraph,
    runtime_engine: Engine,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    with _captured_inserts(runtime_engine) as statements:
        created = _create(runtime_session_factory, graph, "Created through the runtime service.")
    assert len(statements) == 1
    insert_columns = statements[0].split("(", 1)[1].split(")", 1)[0]
    for column in ("system_id", "system_component_id", "provenance_complete"):
        assert column not in insert_columns, column
    # RETURNING of the database-supplied columns stays compatible with the runtime SELECT.
    assert "RETURNING" in statements[0].upper()
    assert created.concurrency_version == 1
    assert _binding(owner_engine, created.id) == (None, None, False, 1)


def test_runtime_cannot_supply_binding_or_provenance_even_as_null(
    graph: RuntimeGraph, runtime_engine: Engine
) -> None:
    source = graph.ids["implementation_id"]
    denied = {
        "system_id": {"system_id": "CAST(:value AS uuid)"},
        "explicit NULL system_id": {"system_id": "NULL"},
        "system_component_id": {"system_component_id": "CAST(:value AS uuid)"},
        "explicit NULL system_component_id": {"system_component_id": "NULL"},
        "provenance_complete": {"provenance_complete": "false"},
    }
    values = {
        "system_id": graph.ids["system_id"],
        "system_component_id": graph.ids["component_id"],
    }
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        for label, extra in denied.items():
            column = next(iter(extra))
            params: dict[str, Any] = {"new": uuid4(), "source": source}
            if ":value" in extra[column]:
                params["value"] = values[column]
            # Privilege denial: no constraint name, independent of any trigger.
            assert _rejected(connection, _copy(extra), **params) == (
                INSUFFICIENT_PRIVILEGE,
                None,
            ), label
        privileges = connection.execute(
            text(
                "SELECT a.attname, has_column_privilege(current_user, a.attrelid, a.attnum, "
                "'INSERT'), has_column_privilege(current_user, a.attrelid, a.attnum, 'UPDATE') "
                "FROM pg_attribute a WHERE a.attrelid = 'control_implementations'::regclass "
                "AND a.attname IN ('system_id', 'system_component_id', 'provenance_complete')"
            )
        ).all()
        # Unbound creation through ordinary column privileges still works.
        created = uuid4()
        connection.execute(text(_copy()), {"new": created, "source": source})
        assert connection.execute(
            text(
                "SELECT system_id, system_component_id FROM control_implementations WHERE id = :i"
            ),
            {"i": created},
        ).one() == (None, None)
    assert {row[0]: (row[1], row[2]) for row in privileges} == {
        "system_id": (False, True),
        "system_component_id": (False, True),
        "provenance_complete": (False, False),
    }


# --- Database enforcement for every role ---------------------------------------------------


def test_owner_cannot_create_a_bound_implementation(
    graph: RuntimeGraph, owner_engine: Engine
) -> None:
    source = graph.ids["implementation_id"]
    system, component = graph.ids["system_id"], graph.ids["component_id"]
    bound = {
        "System only": ({"system_id": "CAST(:system AS uuid)"}, {"system": system}),
        "component only": (
            {"system_component_id": "CAST(:component AS uuid)"},
            {"component": component},
        ),
        "System and component": (
            {
                "system_id": "CAST(:system AS uuid)",
                "system_component_id": "CAST(:component AS uuid)",
            },
            {"system": system, "component": component},
        ),
    }
    with _transaction(owner_engine, OWNER_ROLE) as connection:
        # The owner holds the column privileges: any rejection below is the trigger.
        assert connection.execute(
            text(
                "SELECT has_column_privilege(current_user, 'control_implementations', "
                "'system_id', 'INSERT') AND has_column_privilege(current_user, "
                "'control_implementations', 'system_component_id', 'INSERT')"
            )
        ).scalar_one()
        for label, (extra, values) in bound.items():
            assert _rejected(connection, _copy(extra), new=uuid4(), source=source, **values) == (
                CHECK_VIOLATION,
                CREATED_UNBOUND,
            ), label
        # Valid owner creation: unbound, with or without explicit NULLs.
        for extra in (None, {"system_id": "NULL", "system_component_id": "NULL"}):
            created = uuid4()
            connection.execute(text(_copy(extra)), {"new": created, "source": source})
            assert (
                connection.execute(
                    text("SELECT system_id FROM control_implementations WHERE id = :i"),
                    {"i": created},
                ).scalar_one()
                is None
            )


def _bound_record(graph: RuntimeGraph, **binding: Any) -> ControlImplementationRecord:
    now = datetime.now(UTC)
    return ControlImplementationRecord(
        id=uuid4(),
        tenant_id=graph.tenant_id,
        catalog_id=graph.ids["catalog_id"],
        revision_id=graph.ids["revision_id"],
        oscal_control_id=graph.ids["control"],
        description="Bound at creation.",
        status="in_progress",
        evidence_references=[],
        created_by=graph.actor_id,
        updated_by=graph.actor_id,
        created_at=now,
        updated_at=now,
        concurrency_version=1,
        **binding,
    )


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (RUNTIME_ROLE, (INSUFFICIENT_PRIVILEGE, None)),
        (OWNER_ROLE, (CHECK_VIOLATION, CREATED_UNBOUND)),
    ],
)
def test_failed_bound_creation_leaves_no_partial_business_records(
    role: str,
    expected: tuple[str, str | None],
    graph: RuntimeGraph,
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    engine = runtime_engine if role == RUNTIME_ROLE else owner_engine
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    unbound = _bound_record(graph)
    bound = _bound_record(graph, system_id=graph.ids["system_id"])
    before = _count(owner_engine, "SELECT count(*) FROM control_implementations")
    with pytest.raises(DBAPIError) as error:
        with factory.begin() as session:
            # An earlier valid write of the same unit of work is rolled back as well.
            session.add(unbound)
            session.flush()
            session.add(bound)
            session.flush()
    orig = error.value.orig
    assert (orig.sqlstate, orig.diag.constraint_name) == expected  # type: ignore[union-attr]
    assert _count(owner_engine, "SELECT count(*) FROM control_implementations") == before
    for record in (unbound, bound):
        assert _binding(owner_engine, record.id) is None
        assert (
            _count(
                owner_engine,
                "SELECT count(*) FROM implementation_responsibilities WHERE implementation_id = :i",
                i=record.id,
            )
            == 0
        )


# --- Supported binding lifecycle ------------------------------------------------------------


def test_first_binding_through_the_ssp_association_is_durable_and_write_once(
    graph: RuntimeGraph,
    runtime_engine: Engine,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    runtime = runtime_session_factory
    tenant, actor, ids = graph.tenant_id, graph.actor_id, graph.ids
    ssp = SystemSecurityPlanService(lambda: runtime.begin())
    created = _create(runtime, graph, "Bound through the supported lifecycle.")
    assert _binding(owner_engine, created.id) == (None, None, False, 1)
    component = _component(runtime, graph)
    plan = ssp.associate_implementation(
        tenant,
        actor,
        ids["ssp_id"],
        created.id,
        component,
        expected_version=ssp.get_plan(tenant, ids["ssp_id"])["concurrency_version"],
        expected_implementation_version=created.concurrency_version,
    )
    bound = _binding(owner_engine, created.id)
    assert bound is not None and bound[:3] == (ids["system_id"], component, False)
    assert bound[3] > created.concurrency_version  # the binding is a versioned mutation
    # SSP detach removes the association, never the durable binding.
    ssp.remove_implementation(
        tenant, actor, ids["ssp_id"], created.id, expected_version=plan["concurrency_version"]
    )
    assert _binding(owner_engine, created.id)[:2] == (ids["system_id"], component)  # type: ignore[index]
    other = _component(runtime, graph)
    rejected = {
        "substitute component": {"system_component_id": other},
        "clear component": {"system_component_id": None},
        "clear System": {"system_id": None, "system_component_id": None},
    }
    with _transaction(runtime_engine, RUNTIME_ROLE) as connection:
        for label, columns in rejected.items():
            assignments = ", ".join(f"{column} = :{column}" for column in columns)
            assert _rejected(
                connection,
                f"UPDATE control_implementations SET {assignments} WHERE id = :id",  # noqa: S608
                id=created.id,
                **columns,
            ) == (CHECK_VIOLATION, BINDING_TRIGGER), label


def test_system_binding_then_component_completion_remains_supported(
    graph: RuntimeGraph,
    runtime_engine: Engine,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    created = _create(runtime_session_factory, graph, "Completed in two steps.")
    with runtime_engine.begin() as connection:
        connection.execute(
            text("UPDATE control_implementations SET system_id = :s WHERE id = :i"),
            {"s": graph.ids["system_id"], "i": created.id},
        )
    with runtime_engine.begin() as connection:
        connection.execute(
            text("UPDATE control_implementations SET system_component_id = :c WHERE id = :i"),
            {"c": graph.ids["component_id"], "i": created.id},
        )
    assert _binding(owner_engine, created.id)[:2] == (  # type: ignore[index]
        graph.ids["system_id"],
        graph.ids["component_id"],
    )


# --- Migration c6d4a8e2f0b1 (decisions A and B) --------------------------------------------


def _bindings(connection: Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in connection.execute(
            text(
                "SELECT id, system_id, system_component_id, concurrency_version, xmin::text "
                "FROM control_implementations ORDER BY id"
            )
        )
    ]


def test_populated_upgrade_preserves_existing_bindings_and_business_data(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        command.upgrade(config, JOURNAL_HEAD)
        bindings = _bindings(connection)
        assert any(row[1] is not None for row in bindings)  # historical bound rows exist
        assert any(row[1] is None for row in bindings)  # and unbound ones
        columns = {
            table: names
            for table, names in _columns(connection, schema).items()
            if table not in ("system_journal_heads", EVENTS)
        }
        before = (
            _fingerprints(connection, schema, columns),
            _document_hashes(connection),
            _xmins(connection),
        )
        command.upgrade(config, INTEGRITY_HEAD)
        assert _bindings(connection) == bindings
        assert (
            _fingerprints(connection, schema, columns),
            _document_hashes(connection),
            _xmins(connection),
        ) == before
        # The upgraded schema enforces unbound creation for the owner as well.
        source = graph.ids["implementation_id"]
        assert _rejected(
            connection,
            _copy({"system_id": "CAST(:s AS uuid)"}),
            new=uuid4(),
            source=source,
            s=graph.ids["system_id"],
        ) == (CHECK_VIOLATION, CREATED_UNBOUND)


def _content_event(graph: RuntimeGraph, position: int, columns: list[str]) -> dict[str, Any]:
    return {
        "id": uuid4(),
        "tenant_id": graph.tenant_id,
        "system_id": graph.ids["system_id"],
        "system_position": position,
        "subject_type": "information_system",
        "subject_id": graph.ids["system_id"],
        "operation": "update",
        "event_category": "content",
        "actor_id": graph.actor_id,
        "actor_kind": "human",
        "operation_label": "systems.update",
        "changed_columns": columns,
    }


def test_preflight_reports_duplicate_changed_columns_without_repair(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        command.upgrade(config, JOURNAL_HEAD)
        duplicates = [
            _content_event(graph, 1, ["name", "name"]),
            _content_event(graph, 2, ["description", "name", "description"]),
        ]
        valid = _content_event(graph, 3, ["name", "description"])
        for event_values in (*duplicates, valid):
            _plant(connection, event_values)
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)
        messages = []
        for _ in range(2):
            with pytest.raises(Exception, match="preflight failed") as error:
                command.upgrade(config, INTEGRITY_HEAD)
            messages.append(str(error.value))
        assert messages[0] == messages[1]
        assert f"[data] changed_columns_duplicate ({EVENTS}): " in messages[0]
        assert "2 record(s)" in messages[0]
        assert all(str(values["id"]) in messages[0] for values in duplicates)
        assert str(valid["id"]) not in messages[0]
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            JOURNAL_HEAD
        )
        assert _columns(connection, schema) == columns
        assert _fingerprints(connection, schema, columns) == before  # never deduplicated


@pytest.mark.parametrize(
    ("drift", "finding"),
    [
        (
            "CREATE FUNCTION protect_implementation_created_unbound() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN RETURN NEW; END; $$",
            "function protect_implementation_created_unbound already exists",
        ),
        (
            f"ALTER TABLE {IMPLEMENTATIONS} DISABLE TRIGGER {BINDING_TRIGGER}",
            f"prerequisite trigger {IMPLEMENTATIONS}.{BINDING_TRIGGER} is not enabled",
        ),
    ],
)
def test_unbound_creation_preflight_reports_schema_drift(
    drift: str, finding: str, db_engine: Engine
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, JOURNAL_HEAD)
        connection.exec_driver_sql(drift)
        columns = _columns(connection, schema)
        with pytest.raises(Exception, match="preflight failed") as error:
            command.upgrade(config, INTEGRITY_HEAD)
        assert f"[schema] {finding}" in str(error.value)
        assert _columns(connection, schema) == columns


def test_downgrade_without_journal_evidence_keeps_bindings(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without events the downgrade only removes constraints and the creation trigger:
    bindings and business rows stay unchanged, and bound creation is no longer blocked by
    the (removed) trigger. The exact schema restoration is covered by the integrity module."""
    with _isolated_schema(db_engine) as (connection, config, schema):
        _populate(connection, monkeypatch, config)
        command.upgrade(config, INTEGRITY_HEAD)
        bindings = _bindings(connection)
        command.downgrade(config, JOURNAL_HEAD)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            JOURNAL_HEAD
        )
        assert _bindings(connection) == bindings
        assert (
            connection.execute(
                text(
                    "SELECT count(*) FROM pg_trigger WHERE tgname = :n "
                    "AND tgrelid = 'control_implementations'::regclass"
                ),
                {"n": CREATED_UNBOUND},
            ).scalar_one()
            == 0
        )
