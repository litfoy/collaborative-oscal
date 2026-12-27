# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c4a PostgreSQL evidence: participation journal schema and coverage
foundation (ADR 0029 §7, §8, §9, §11, §13). Acceptance IDs F01–F25 are named per test.

Evidence classes are kept apart:

* **Runtime business evidence** uses the unchanged application services on verified
  ``oscal_runtime`` connections (and the provisioner credential for denial checks).
* **Structural fixtures** use the owner credential inside transactions that are always
  rolled back. They insert controlled journal rows only to prove constraints; they are not
  capture algorithms and no production code path appends events in 29.1c4a.
* **Migration rehearsals** run in isolated, rolled-back schemas.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.application.assessment_results import AssessmentResultService
from app.application.implementations import ImplementationService
from app.application.system_security_plans import SystemSecurityPlanService
from app.domain.implementations import (
    ImplementationInformation,
    ImplementationStatus,
    OscalImplementationStatus,
    Responsibility,
    ResponsibilityKind,
)
from app.persistence.database_roles import (
    OWNER_ROLE,
    PROVISIONER_ROLE,
    RUNTIME_ROLE,
    apply_privileges,
)
from app.persistence.models import Base
from tests.runtime_workflow import RuntimeGraph, build_runtime_graph, grc, runtime_actor
from tests.test_actor_identity_postgres import _columns, _fingerprints, _isolated_schema
from tests.test_relational_integrity_postgres import (
    _catalog,
    _document_hashes,
    _publish_result,
)
from tests.test_relational_integrity_postgres import (
    _populate as _populate_29_1c2,
)
from tests.test_responsibility_assignments_postgres import _accepted, _rejected

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

ALEMBIC_INI = Path(__file__).parents[3] / "alembic.ini"
ASSIGNMENT_HEAD = "a7c3e9f1b5d2"
JOURNAL_HEAD = "f3b8c2d6a9e4"
# Forward structural integrity correction of the (unaccepted) foundation, including PO
# decisions A (unique changed columns) and B (unbound implementation creation).
INTEGRITY_HEAD = "c6d4a8e2f0b1"
# Forward correction of the published integrity revision: association facts are ordered by
# System journal position, never by occurred_at; head.
ORDERING_HEAD = "e8b2f4c6d0a3"
HEADS = "system_journal_heads"
EVENTS = "participation_events"
JOURNAL_TABLES = (HEADS, EVENTS)
CHECK_VIOLATION = "23514"
RESTRICT_VIOLATION = "23001"
FK_VIOLATION = "23503"
UNIQUE_VIOLATION = "23505"
INSUFFICIENT_PRIVILEGE = "42501"
FEATURE_NOT_SUPPORTED = "0A000"
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
FUNCTIONS = {
    "initialize_system_journal_head": True,
    "protect_system_journal_head": False,
    "require_system_journal_head": False,
    "protect_participation_event": False,
    "protect_implementation_provenance": False,
    "verify_participation_association": False,
    "protect_implementation_created_unbound": False,
}
TRIGGERS = {
    ("information_systems", "trg_system_journal_head_initialize"),
    (HEADS, "trg_system_journal_head_protect"),
    (HEADS, "trg_system_journal_head_no_truncate"),
    (HEADS, "trg_system_journal_head_required"),
    (EVENTS, "trg_participation_event_protect"),
    (EVENTS, "trg_participation_event_no_truncate"),
    (EVENTS, "trg_participation_event_association"),
    ("control_implementations", "trg_implementation_provenance"),
    ("control_implementations", "trg_implementation_created_unbound"),
}
PRE_ACTIVATION = "trg_system_journal_head_pre_activation"
PROVENANCE = "trg_implementation_provenance"
ROUTING = "trg_participation_event_routing"
APPEND_ONLY = "trg_participation_event_append_only"


# --- Helpers ------------------------------------------------------------------------------


def _information(responsibilities: list[Responsibility], description: str) -> Any:
    return ImplementationInformation(
        description,
        ImplementationStatus.IN_PROGRESS,
        [],
        responsibilities,
        OscalImplementationStatus.IMPLEMENTED,
        None,
    )


def _system_kwargs(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "organization_id": None,
        "description": "Journal probe System.",
        "system_boundary": "Probe boundary.",
        "system_ids": [{"id": f"{uuid4()}.example", "identifier_type": "https://example.test/id"}],
        "information_types": [{"title": "Data", "description": "Data."}],
        "operational_status": "operational",
        "status_remarks": None,
        "security_sensitivity_level": None,
    }


@pytest.fixture
def graph(runtime_engine: Engine, owner_engine: Engine) -> RuntimeGraph:
    runtime = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    owner = sessionmaker(bind=owner_engine, expire_on_commit=False)
    result = build_runtime_graph(runtime, owner)
    result.ids["member_id"] = runtime_actor(runtime, owner, result.tenant_id).id
    return result


@contextmanager
def _owner_transaction(engine: Engine) -> Iterator[Connection]:
    """Structural fixture: owner credential, always rolled back."""
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            assert connection.execute(text("SELECT current_user")).scalar_one() == OWNER_ROLE
            yield connection
        finally:
            transaction.rollback()


def _scalar(engine: Engine, sql: str, **params: object) -> Any:
    with engine.connect() as connection:
        return connection.execute(text(sql), params).scalar_one()


def _head(engine: Engine, system_id: UUID) -> tuple[Any, ...] | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT tenant_id, last_position, coverage_origin "  # noqa: S608
                f"FROM {HEADS} WHERE system_id = :s"
            ),
            {"s": system_id},
        ).one_or_none()
    return None if row is None else tuple(row)


def _tenant_events(engine: Engine, tenant_id: UUID) -> int:
    return int(
        _scalar(engine, f"SELECT count(*) FROM {EVENTS} WHERE tenant_id = :t", t=tenant_id)  # noqa: S608
    )


def _insert_event(values: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    columns = ", ".join(values)
    placeholders = ", ".join(f":{name}" for name in values)
    return f"INSERT INTO {EVENTS} ({columns}) VALUES ({placeholders})", values  # noqa: S608


def _event_rejected(connection: Connection, values: dict[str, Any]) -> tuple[str, str | None]:
    sql, params = _insert_event(values)
    return _rejected(connection, sql, **params)


def _event_accepted(connection: Connection, values: dict[str, Any]) -> None:
    sql, params = _insert_event(values)
    connection.execute(text(sql), params)


def _assignment(engine: Engine, implementation_id: UUID) -> tuple[Any, ...]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text(
                    "SELECT id, kind, role, user_id FROM implementation_responsibilities "
                    "WHERE implementation_id = :i AND removed_at IS NULL ORDER BY id LIMIT 1"
                ),
                {"i": implementation_id},
            ).one()
        )


def _unbound_implementation(runtime: sessionmaker[Session], graph: RuntimeGraph) -> UUID:
    ids = graph.ids
    return (
        ImplementationService(lambda: runtime.begin())
        .create(
            graph.tenant_id,
            graph.actor_id,
            ids["catalog_id"],
            ids["revision_id"],
            ids["control"],
            None,
            None,
            _information([], "Unbound probe implementation."),
        )
        .id
    )


class _Bases:
    """Valid structural event shapes for one runtime graph (owner fixture only)."""

    def __init__(self, graph: RuntimeGraph, owner_engine: Engine) -> None:
        self.graph = graph
        self.ids = graph.ids
        self.responsibility = _assignment(owner_engine, self.ids["implementation_id"])
        # The runtime graph's actual SSP association (attach facts must describe an existing
        # association exactly; trg_participation_event_association, c6d4a8e2f0b1).
        with owner_engine.connect() as connection:
            self.association_id = connection.execute(
                text(
                    "SELECT id FROM system_security_plan_implementations WHERE tenant_id = :t "
                    "AND system_security_plan_id = :p AND implementation_id = :i"
                ),
                {"t": graph.tenant_id, "p": self.ids["ssp_id"], "i": self.ids["implementation_id"]},
            ).scalar_one()

    def common(self, **overrides: Any) -> dict[str, Any]:
        values = {
            "id": uuid4(),
            "tenant_id": self.graph.tenant_id,
            "system_id": self.ids["system_id"],
            "system_position": 1,
            "implementation_id": None,
            "subject_type": "information_system",
            "subject_id": self.ids["system_id"],
            "operation": "update",
            "event_category": "content",
            "actor_id": self.graph.actor_id,
            "actor_kind": "human",
            "operation_label": "systems.update",
            "changed_columns": ["name"],
        }
        values.update(overrides)
        return values

    def binding(self, **overrides: Any) -> dict[str, Any]:
        implementation = self.ids["implementation_id"]
        values = self.common(
            system_position=2,
            implementation_id=implementation,
            subject_type="control_implementation",
            subject_id=implementation,
            event_category="first_binding",
            operation_label="ssp.associate_implementation",
            changed_columns=None,
            binding_coverage="gap",
        )
        values.update(overrides)
        return values

    def responsibility_event(self, **overrides: Any) -> dict[str, Any]:
        assignment_id, kind, role, user_id = self.responsibility
        values = self.common(
            system_position=3,
            implementation_id=self.ids["implementation_id"],
            subject_type="implementation_responsibility",
            subject_id=assignment_id,
            operation="insert",
            event_category="responsibility",
            operation_label="implementations.update",
            changed_columns=None,
            responsibility_id=assignment_id,
            responsibility_transition="created",
            assignment_kind=kind,
            assignment_role=role,
            assignee_user_id=user_id,
            old_decision_state=None,
            new_decision_state="pending",
        )
        values.update(overrides)
        return values

    def association(self, **overrides: Any) -> dict[str, Any]:
        values = self.common(
            system_position=4,
            implementation_id=self.ids["implementation_id"],
            subject_type="system_security_plan_implementation",
            subject_id=self.association_id,
            operation="insert",
            event_category="association",
            operation_label="ssp.associate_implementation",
            changed_columns=None,
            system_security_plan_id=self.ids["ssp_id"],
        )
        values.update(overrides)
        return values


# --- F01 Clean installation ---------------------------------------------------------------


def test_f01_single_alembic_head_retains_the_journal_foundation() -> None:
    script = ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))
    head = script.get_current_head()
    assert head is not None
    # The deployment head descends from the foundation and its forward corrections.
    ancestors = {revision.revision for revision in script.iterate_revisions(head, "base")}
    assert ORDERING_HEAD in ancestors
    assert script.get_revision(ORDERING_HEAD).down_revision == INTEGRITY_HEAD
    assert script.get_revision(INTEGRITY_HEAD).down_revision == JOURNAL_HEAD
    assert script.get_revision(JOURNAL_HEAD).down_revision == ASSIGNMENT_HEAD


def test_f01_clean_installation_creates_the_expected_schema(db_engine: Engine) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, "head")
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            ScriptDirectory.from_config(config).get_current_head()
        )
        columns = _columns(connection, schema)
        assert columns[HEADS] == ["tenant_id", "system_id", "last_position", "coverage_origin"]
        assert columns[EVENTS] == [column.name for column in Base.metadata.tables[EVENTS].columns]
        assert columns["control_implementations"][-1] == "provenance_complete"
        types = dict(
            connection.execute(
                text(
                    "SELECT table_name || '.' || column_name, data_type || ' ' || is_nullable "
                    "FROM information_schema.columns WHERE table_schema = :s AND column_name IN "
                    "('last_position', 'system_position', 'provenance_complete', 'occurred_at')"
                ),
                {"s": schema},
            ).all()
        )
        assert types == {
            f"{HEADS}.last_position": "bigint NO",
            f"{EVENTS}.system_position": "bigint YES",
            f"{EVENTS}.occurred_at": "timestamp with time zone NO",
            "control_implementations.provenance_complete": "boolean NO",
        }
        # Every ORM-declared constraint and index exists under the same name.
        constraints = set(
            connection.execute(
                text("SELECT conname FROM pg_constraint WHERE connamespace = to_regnamespace(:s)"),
                {"s": schema},
            ).scalars()
        )
        indexes = set(
            connection.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = :s"), {"s": schema}
            ).scalars()
        )
        for table in JOURNAL_TABLES:
            for constraint in Base.metadata.tables[table].constraints:
                if constraint.name and not constraint.name.startswith("pk_"):
                    assert constraint.name in constraints, constraint.name
            for index in Base.metadata.tables[table].indexes:
                assert index.name in indexes, index.name
        assert {"pk_system_journal_heads", "pk_participation_events"} <= constraints
        assert {
            "uq_user_identities_id_actor_kind",
            "uq_implementation_responsibilities_event_identity",
        } <= constraints
        triggers = set(
            connection.execute(
                text(
                    "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c "
                    "ON c.oid = t.tgrelid WHERE c.relnamespace = to_regnamespace(:s) "
                    "AND NOT t.tgisinternal AND t.tgenabled = 'O'"
                ),
                {"s": schema},
            ).all()
        )
        assert TRIGGERS <= {tuple(row) for row in triggers}
        # A clean installation has no System, head or event.
        for table in (*JOURNAL_TABLES, "information_systems"):
            assert connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one() == 0  # noqa: S608


def test_f01_f14_public_journal_objects_are_owner_owned_and_closed_to_business_roles(
    owner_engine: Engine,
) -> None:
    with owner_engine.connect() as connection:
        owners = dict(
            connection.execute(
                text(
                    "SELECT relname, pg_get_userbyid(relowner) FROM pg_class "
                    "WHERE oid IN ('public.system_journal_heads'::regclass, "
                    "'public.participation_events'::regclass)"
                )
            ).all()
        )
        granted = connection.execute(
            text(
                "SELECT t.name, r.role, p.privilege FROM unnest(CAST(:tables AS text[])) t(name) "
                "CROSS JOIN unnest(ARRAY['public', :runtime, :provisioner]) r(role) "
                "CROSS JOIN unnest(CAST(:privileges AS text[])) p(privilege) "
                "WHERE has_table_privilege(r.role, 'public.' || t.name, p.privilege) "
                "OR has_any_column_privilege(r.role, 'public.' || t.name, "
                "CASE WHEN p.privilege IN ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES') "
                "THEN p.privilege ELSE 'SELECT' END)"
            ),
            {
                "tables": list(JOURNAL_TABLES),
                "runtime": RUNTIME_ROLE,
                "provisioner": PROVISIONER_ROLE,
                "privileges": list(TABLE_PRIVILEGES),
            },
        ).all()
        acl = connection.execute(
            text(
                "SELECT relname, relacl::text FROM pg_class WHERE relname = ANY(:t) "
                "AND relnamespace = 'public'::regnamespace"
            ),
            {"t": list(JOURNAL_TABLES)},
        ).all()
    assert owners == {HEADS: OWNER_ROLE, EVENTS: OWNER_ROLE}
    assert granted == []
    for _, entries in acl:
        assert entries is None or RUNTIME_ROLE not in entries and PROVISIONER_ROLE not in entries


# --- F02–F04, F06–F08, F19 Populated upgrade from 29.1c3 ----------------------------------


def _populate(connection: Connection, monkeypatch: pytest.MonkeyPatch, config: Any) -> RuntimeGraph:
    """Populated 29.1c3 state: the 29.1c2 graph (published SSP/AP/AR versions, imported AR,
    bound implementation, second System) upgraded to a7c3e9f1b5d2, plus an unbound
    implementation, a role-only assignment and a removed (tombstoned) assignment."""
    graph = _populate_29_1c2(connection, monkeypatch, config)
    command.upgrade(config, ASSIGNMENT_HEAD)
    unbound = uuid4()
    connection.execute(
        text(
            "INSERT INTO control_implementations (id, tenant_id, organization_id, profile_id, "
            "profile_import_id, catalog_id, revision_id, oscal_control_id, description, status, "
            "oscal_implementation_status, oscal_status_explanation, evidence_references, "
            "created_by, updated_by, created_at, updated_at, concurrency_version) "
            "SELECT :id, tenant_id, organization_id, profile_id, profile_import_id, catalog_id, "
            "revision_id, oscal_control_id, 'Unbound legacy implementation.', status, "
            "oscal_implementation_status, oscal_status_explanation, evidence_references, "
            "created_by, updated_by, created_at, updated_at, 3 "
            "FROM control_implementations WHERE id = :source"
        ),
        {"id": unbound, "source": graph.ids["implementation_id"]},
    )
    insert = (
        "INSERT INTO implementation_responsibilities (id, tenant_id, implementation_id, kind, "
        "user_id, role) VALUES (:id, :tenant, :impl, :kind, :user, :role)"
    )
    removed = uuid4()
    for values in (
        {"id": uuid4(), "kind": "participant", "user": None, "role": "Security team"},
        {"id": removed, "kind": "responsible", "user": graph.actor_id, "role": "Operator"},
    ):
        connection.execute(text(insert), {**values, "tenant": graph.tenant_id, "impl": unbound})
    connection.execute(
        text("UPDATE implementation_responsibilities SET removed_at = now() WHERE id = :id"),
        {"id": removed},
    )
    graph.ids.update(unbound_id=unbound, removed_assignment_id=removed)
    return graph


def _xmins(connection: Connection) -> dict[str, list[tuple[str, str]]]:
    return {
        table: [
            (str(row[0]), str(row[1]))
            for row in connection.execute(
                text(f"SELECT id, xmin::text FROM {table} ORDER BY id")  # noqa: S608
            )
        ]
        for table in (
            "information_systems",
            "control_implementations",
            "implementation_responsibilities",
            "system_security_plan_implementations",
        )
    }


def test_f02_f19_upgrade_of_populated_29_1c3_database_preserves_and_classifies_history(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        legacy_columns = _columns(connection, schema)
        assert HEADS not in legacy_columns
        before = _fingerprints(connection, schema, legacy_columns)
        documents = _document_hashes(connection)
        xmins = _xmins(connection)
        assert all(documents.values())
        assert before["information_systems"][0] == 2
        assert before["system_security_plan_implementations"][0] >= 1

        command.upgrade(config, JOURNAL_HEAD)

        # F02/F06/F07/F08: every pre-existing column of every table is byte-identical:
        # identities, bindings, assignments (pending, role-only, tombstone), associations,
        # tokens, audit timestamps, version identities, import provenance and documents.
        assert _fingerprints(connection, schema, legacy_columns) == before
        assert _document_hashes(connection) == documents
        # F19: no business row was written at all (no UPDATE, no token bump).
        assert _xmins(connection) == xmins

        # F03: exactly one legacy_gap head at position 0 per existing System; no events.
        heads = connection.execute(
            text(
                "SELECT s.id, h.tenant_id = s.tenant_id, h.last_position, h.coverage_origin "
                f"FROM information_systems s LEFT JOIN {HEADS} h ON h.system_id = s.id "  # noqa: S608
                "ORDER BY s.id"
            )
        ).all()
        assert len(heads) == 2
        assert {tuple(row)[1:] for row in heads} == {(True, 0, "legacy_gap")}
        assert connection.execute(text(f"SELECT count(*) FROM {HEADS}")).scalar_one() == 2  # noqa: S608
        assert connection.execute(text(f"SELECT count(*) FROM {EVENTS}")).scalar_one() == 0  # noqa: S608

        # F04: bound and unbound implementations are incomplete; bindings unchanged.
        provenance = connection.execute(
            text(
                "SELECT system_id IS NOT NULL, provenance_complete, count(*) "
                "FROM control_implementations GROUP BY 1, 2 ORDER BY 1"
            )
        ).all()
        assert [tuple(row)[:2] for row in provenance] == [(False, False), (True, False)]
        assert (
            connection.execute(
                text("SELECT system_id FROM control_implementations WHERE id = :id"),
                {"id": graph.ids["implementation_id"]},
            ).scalar_one()
            == graph.ids["system_id"]
        )
        # F08: assignment states as accepted in 29.1c3.
        states = connection.execute(
            text(
                "SELECT user_id IS NULL, decision_state, removed_at IS NULL, count(*) "
                "FROM implementation_responsibilities GROUP BY 1, 2, 3 ORDER BY 1, 3"
            )
        ).all()
        assert [tuple(row)[:3] for row in states] == [
            (False, "pending", False),
            (False, "pending", True),
            (True, None, True),
        ]


# --- F09/F10 Preflight --------------------------------------------------------------------


def test_f09_preflight_rejects_impossible_pre_activation_decisions_without_repair(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        # Simulated historical corruption: a decision recorded by bypassing the lifecycle.
        trigger = "trg_implementation_responsibility_lifecycle"
        connection.exec_driver_sql(
            f"ALTER TABLE implementation_responsibilities DISABLE TRIGGER {trigger}"
        )
        corrupted = connection.execute(
            text(
                "UPDATE implementation_responsibilities SET decision_state = 'confirmed' "
                "WHERE implementation_id = :i AND user_id IS NOT NULL AND removed_at IS NULL "
                "RETURNING id"
            ),
            {"i": graph.ids["implementation_id"]},
        ).scalar_one()
        connection.exec_driver_sql(
            f"ALTER TABLE implementation_responsibilities ENABLE TRIGGER {trigger}"
        )
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)

        messages = []
        for _ in range(2):
            with pytest.raises(Exception, match="preflight failed") as error:
                command.upgrade(config, JOURNAL_HEAD)
            messages.append(str(error.value))

        assert messages[0] == messages[1]  # deterministic
        assert "[data] assignment_decision_before_activation" in messages[0]
        assert "1 record(s)" in messages[0] and str(corrupted) in messages[0]
        assert "nothing" in messages[0] and "Owner" not in messages[0]
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            ASSIGNMENT_HEAD
        )
        assert _columns(connection, schema) == columns
        assert _fingerprints(connection, schema, columns) == before


@pytest.mark.parametrize(
    ("drift", "finding"),
    [
        (
            "ALTER TABLE control_implementations DISABLE TRIGGER "
            "trg_implementation_binding_write_once",
            "prerequisite trigger control_implementations.trg_implementation_binding_write_once "
            "is not enabled",
        ),
        (
            "DROP TRIGGER trg_implementation_identity ON control_implementations",
            "prerequisite trigger control_implementations.trg_implementation_identity is missing",
        ),
        (
            "ALTER TABLE system_security_plans DROP CONSTRAINT uq_system_security_plans_system "
            "CASCADE",
            "prerequisite key system_security_plans.uq_system_security_plans_system",
        ),
        (
            "CREATE TABLE system_journal_heads (x int)",
            "relation system_journal_heads already exists",
        ),
        (
            "ALTER TABLE control_implementations ADD COLUMN provenance_complete boolean",
            "column control_implementations.provenance_complete already exists",
        ),
        (
            "CREATE FUNCTION protect_participation_event() RETURNS int LANGUAGE sql AS 'SELECT 1'",
            "function protect_participation_event already exists",
        ),
    ],
)
def test_f10_schema_drift_produces_deterministic_findings(
    drift: str, finding: str, db_engine: Engine
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, ASSIGNMENT_HEAD)
        connection.exec_driver_sql(drift)
        columns = _columns(connection, schema)
        messages = []
        for _ in range(2):
            with pytest.raises(Exception, match="preflight failed") as error:
                command.upgrade(config, JOURNAL_HEAD)
            messages.append(str(error.value))
        assert messages[0] == messages[1]
        assert f"[schema] {finding}" in messages[0]
        assert _columns(connection, schema) == columns
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            ASSIGNMENT_HEAD
        )


# --- F05, F18, F19, F20, F25 Runtime business evidence -----------------------------------


def test_f05_f20_f25_existing_writers_stay_compatible_and_capture_nothing(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    runtime = runtime_session_factory
    tenant, ids = graph.tenant_id, graph.ids
    ssp = SystemSecurityPlanService(lambda: runtime.begin())
    implementations = ImplementationService(lambda: runtime.begin())

    # The graph was created entirely by runtime writers: System, component, implementation
    # (unbound create + SSP association binding), SSP version, AP version and AR.
    assert _head(owner_engine, ids["system_id"]) == (tenant, 0, "legacy_gap")
    assert (
        _scalar(
            owner_engine,
            "SELECT provenance_complete FROM control_implementations WHERE id = :i",
            i=ids["implementation_id"],
        )
        is False
    )
    # F19: head initialization did not advance the new System's token.
    assert ssp.get_system(tenant, ids["system_id"])["concurrency_version"] >= 1
    created = ssp.create_system(tenant, graph.actor_id, **_system_kwargs("Second runtime System"))
    assert created["concurrency_version"] == 1
    assert _head(owner_engine, created["id"]) == (tenant, 0, "legacy_gap")

    # Edits through every relevant supported writer.
    system = ssp.get_system(tenant, created["id"])
    edited = {
        key: value for key, value in _system_kwargs("Renamed").items() if key != "organization_id"
    }
    ssp.update_system(
        tenant,
        graph.actor_id,
        created["id"],
        expected_version=system["concurrency_version"],
        **edited,
    )
    current = implementations.get(tenant, ids["implementation_id"])
    team = Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")
    member = Responsibility(ResponsibilityKind.RESPONSIBLE, ids["member_id"], "Operator")
    grown = implementations.update(
        tenant,
        graph.actor_id,
        current.id,
        expected_version=current.concurrency_version,
        information=_information([*current.responsibilities, team, member], "Edited."),
    )
    implementations.update(
        tenant,
        graph.actor_id,
        current.id,
        expected_version=grown.concurrency_version,
        information=_information([team], "Edited again."),
    )
    unbound = _unbound_implementation(runtime, graph)
    plan = ssp.get_plan(tenant, ids["ssp_id"])
    version = ssp.create_version(
        tenant, graph.actor_id, ids["ssp_id"], expected_version=plan["concurrency_version"]
    )
    assert version["created"]
    ssp.remove_implementation(
        tenant,
        graph.actor_id,
        ids["ssp_id"],
        ids["implementation_id"],
        expected_version=ssp.get_plan(tenant, ids["ssp_id"])["concurrency_version"],
    )
    _publish_result(runtime, graph, ids)
    assert AssessmentResultService(lambda: runtime.begin()).get_result(tenant, ids["ar_id"])

    # F25: no authoritative capture began; heads stay legacy_gap at 0.
    assert _tenant_events(owner_engine, tenant) == 0
    with owner_engine.connect() as connection:
        heads = connection.execute(
            text(
                f"SELECT s.id, h.last_position, h.coverage_origin FROM information_systems s "  # noqa: S608
                f"LEFT JOIN {HEADS} h ON h.tenant_id = s.tenant_id AND h.system_id = s.id "
                "WHERE s.tenant_id = :t"
            ),
            {"t": tenant},
        ).all()
        provenance = connection.execute(
            text(
                "SELECT id, system_id, provenance_complete FROM control_implementations "
                "WHERE tenant_id = :t"
            ),
            {"t": tenant},
        ).all()
    assert len(heads) == 2 and {tuple(row)[1:] for row in heads} == {(0, "legacy_gap")}
    # The removed association does not unbind; nothing becomes complete.
    assert {row.id: row.system_id for row in provenance}[ids["implementation_id"]] == ids[
        "system_id"
    ]
    assert {row.id for row in provenance} >= {unbound, ids["implementation_id"]}
    assert {row.provenance_complete for row in provenance} == {False}


def test_f18_head_initialization_is_atomic_with_system_creation(
    graph: RuntimeGraph, runtime_engine: Engine, owner_engine: Engine
) -> None:
    insert = (
        "INSERT INTO information_systems (id, tenant_id, name, system_ids, information_types, "
        "created_by, updated_by, created_at, updated_at, concurrency_version) VALUES "
        "(:id, :tenant, 'Atomic probe', '[]', '[]', :actor, :actor, now(), now(), 1)"
    )
    params = {"tenant": graph.tenant_id, "actor": graph.actor_id}
    rolled_back, savepoint_lost, committed = uuid4(), uuid4(), uuid4()

    # Runtime: rollback of the creating transaction or savepoint removes the head as well.
    with runtime_engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(text(insert), {**params, "id": rolled_back})
        transaction.rollback()
    with runtime_engine.connect() as connection:
        transaction = connection.begin()
        savepoint = connection.begin_nested()
        connection.execute(text(insert), {**params, "id": savepoint_lost})
        savepoint.rollback()
        connection.execute(text(insert), {**params, "id": committed})
        transaction.commit()
    assert _head(owner_engine, rolled_back) is None
    assert _head(owner_engine, savepoint_lost) is None
    assert _head(owner_engine, committed) == (graph.tenant_id, 0, "legacy_gap")
    assert (
        _scalar(
            owner_engine,
            "SELECT count(*) FROM information_systems WHERE id = ANY(:ids)",
            ids=[rolled_back, savepoint_lost, committed],
        )
        == 1
    )

    with _owner_transaction(owner_engine) as connection:
        # A failing head initialization aborts the System insert.
        failing = uuid4()
        connection.exec_driver_sql(
            f"ALTER TABLE {HEADS} ADD CONSTRAINT zz_probe_failure CHECK (false) NOT VALID"
        )
        assert _rejected(connection, insert, **params, id=failing) == (
            CHECK_VIOLATION,
            "zz_probe_failure",
        )
        assert (
            connection.execute(
                text("SELECT count(*) FROM information_systems WHERE id = :id"), {"id": failing}
            ).scalar_one()
            == 0
        )
    with _owner_transaction(owner_engine) as connection:
        # No duplicate head; no System without head; no head without System.
        assert _rejected(
            connection,
            f"INSERT INTO {HEADS} VALUES (:tenant, :system, 0, 'legacy_gap')",  # noqa: S608
            tenant=graph.tenant_id,
            system=committed,
        ) == (UNIQUE_VIOLATION, "pk_system_journal_heads")
        assert _rejected(
            connection,
            f"INSERT INTO {HEADS} VALUES (:tenant, :system, 0, 'legacy_gap')",  # noqa: S608
            tenant=graph.tenant_id,
            system=uuid4(),
        ) == (FK_VIOLATION, "fk_system_journal_heads_system")
        assert _rejected(
            connection, "DELETE FROM information_systems WHERE id = :id", id=committed
        ) == (FK_VIOLATION, "fk_system_journal_heads_system")
        delete_head = f"DELETE FROM {HEADS} WHERE system_id = :id"  # noqa: S608
        immediate = "SET CONSTRAINTS trg_system_journal_head_required IMMEDIATE"
        savepoint = connection.begin_nested()
        connection.execute(text(delete_head), {"id": committed})
        assert _rejected(connection, immediate) == (
            RESTRICT_VIOLATION,
            "trg_system_journal_head_required",
        )
        savepoint.rollback()
        # Removing the empty head together with its System is the only permitted deletion.
        savepoint = connection.begin_nested()
        connection.execute(text(delete_head), {"id": committed})
        connection.execute(
            text("DELETE FROM information_systems WHERE id = :id"), {"id": committed}
        )
        connection.execute(text(immediate))
        savepoint.rollback()
    # Without SET CONSTRAINTS the orphaning deletion fails at commit and changes nothing.
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        connection.execute(text(f"DELETE FROM {HEADS} WHERE system_id = :id"), {"id": committed})  # noqa: S608
        with pytest.raises(Exception, match="Every System requires its journal head"):
            transaction.commit()
    assert _head(owner_engine, committed) == (graph.tenant_id, 0, "legacy_gap")


# --- F11/F12 Routing and event shape (owner structural fixtures) --------------------------


def test_f11_cross_tenant_and_misrouted_journal_rows_are_rejected(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    runtime = runtime_session_factory
    owner = sessionmaker(bind=owner_engine, expire_on_commit=False)
    other_tenant = grc(owner).create_tenant("Journal other tenant", f"jo-{uuid4().hex}")
    other_actor = runtime_actor(runtime, owner, other_tenant.id)
    other_system = SystemSecurityPlanService(lambda: runtime.begin()).create_system(
        other_tenant.id, other_actor.id, **_system_kwargs("Other tenant System")
    )["id"]
    same_tenant_system = SystemSecurityPlanService(lambda: runtime.begin()).create_system(
        graph.tenant_id, graph.actor_id, **_system_kwargs("Sibling System")
    )["id"]
    unbound = _unbound_implementation(runtime, graph)
    bases = _Bases(graph, owner_engine)
    implementation = graph.ids["implementation_id"]

    with _owner_transaction(owner_engine) as connection:
        assert _rejected(
            connection,
            f"INSERT INTO {HEADS} VALUES (:tenant, :system, 0, 'legacy_gap')",  # noqa: S608
            tenant=other_tenant.id,
            system=graph.ids["system_id"],
        ) == (FK_VIOLATION, "fk_system_journal_heads_system")
        cases = {
            "system of another tenant": (
                bases.common(tenant_id=other_tenant.id, actor_id=other_actor.id),
                (FK_VIOLATION, "fk_participation_events_head"),
            ),
            "foreign System under own tenant": (
                bases.common(system_id=other_system, subject_id=other_system),
                (FK_VIOLATION, "fk_participation_events_head"),
            ),
            "implementation of another tenant": (
                bases.common(
                    tenant_id=other_tenant.id,
                    actor_id=other_actor.id,
                    system_id=None,
                    system_position=None,
                    implementation_id=unbound,
                    subject_type="control_implementation",
                    subject_id=unbound,
                ),
                (FK_VIOLATION, "fk_participation_events_implementation"),
            ),
            "bound implementation without System": (
                bases.common(
                    system_id=None,
                    system_position=None,
                    implementation_id=implementation,
                    subject_type="control_implementation",
                    subject_id=implementation,
                ),
                (CHECK_VIOLATION, ROUTING),
            ),
            "bound implementation routed to a sibling System": (
                bases.common(
                    system_id=same_tenant_system,
                    implementation_id=implementation,
                    subject_type="control_implementation",
                    subject_id=implementation,
                ),
                (CHECK_VIOLATION, ROUTING),
            ),
            "unbound implementation routed to a System": (
                bases.common(
                    implementation_id=unbound,
                    subject_type="control_implementation",
                    subject_id=unbound,
                ),
                (CHECK_VIOLATION, ROUTING),
            ),
            "SSP of another System": (
                bases.association(system_security_plan_id=uuid4()),
                (FK_VIOLATION, "fk_participation_events_plan"),
            ),
            "assignment of another implementation": (
                bases.responsibility_event(
                    implementation_id=unbound,
                    system_id=None,
                    system_position=None,
                ),
                (FK_VIOLATION, "fk_participation_events_responsibility"),
            ),
            "assignment with a different role": (
                bases.responsibility_event(assignment_role="Changed"),
                (FK_VIOLATION, "fk_participation_events_responsibility"),
            ),
            "assignment with a different assignee": (
                bases.responsibility_event(assignee_user_id=graph.ids["member_id"]),
                (CHECK_VIOLATION, "trg_participation_event_assignment"),
            ),
            "actor kind differing from the identity": (
                bases.common(actor_kind="technical"),
                (FK_VIOLATION, "fk_participation_events_actor"),
            ),
            "unknown actor": (
                bases.common(actor_id=uuid4()),
                (FK_VIOLATION, "fk_participation_events_actor"),
            ),
        }
        for label, (values, expected) in cases.items():
            assert _event_rejected(connection, values) == expected, label
        # Legitimate unbound implementation activity: no System, no position.
        _event_accepted(
            connection,
            bases.common(
                system_id=None,
                system_position=None,
                implementation_id=unbound,
                subject_type="control_implementation",
                subject_id=unbound,
                operation="insert",
                changed_columns=[],
                operation_label="implementations.create",
            ),
        )


SHAPE_CASES: dict[str, tuple[str, dict[str, Any], set[str]]] = {
    "position without System": ("common", {"system_position": None}, {"position"}),
    "non-positive position": ("common", {"system_position": 0}, {"position"}),
    "unknown subject": ("common", {"subject_type": "tenant"}, {"subject_type", "subject_category"}),
    "unknown operation": ("common", {"operation": "upsert"}, {"operation"}),
    "unknown category": (
        "common",
        {"event_category": "note"},
        {"category", "subject_category", "changed_columns"},
    ),
    "unknown actor kind": ("common", {"actor_kind": "robot"}, {"actor_kind"}),
    "free-form label": ("common", {"operation_label": "Edit System"}, {"operation_label"}),
    "content without columns": ("common", {"changed_columns": None}, {"changed_columns"}),
    "empty update": ("common", {"changed_columns": []}, {"changed_columns"}),
    "bookkeeping only": ("common", {"changed_columns": ["updated_at"]}, {"changed_columns"}),
    "NULL column name": ("common", {"changed_columns": ["name", None]}, {"changed_columns"}),
    "malformed column": ("common", {"changed_columns": ["name;drop"]}, {"changed_columns"}),
    "System subject mismatch": ("common", {"subject_id": "random"}, {"system_subject"}),
    "System subject with implementation": (
        "common",
        {"implementation_id": "bound"},
        {"implementation"},
    ),
    "coverage on content": ("common", {"binding_coverage": "gap"}, {"binding"}),
    "plan on System subject": ("common", {"system_security_plan_id": "ssp"}, {"plan"}),
    "assignment on content": ("common", {"assignment_kind": "accountable"}, {"responsibility"}),
    "unrouted System component": (
        "common",
        {
            "system_id": None,
            "system_position": None,
            "subject_type": "system_component",
            "subject_id": "component",
            "system_component_id": "component",
        },
        {"routing"},
    ),
    "binding without coverage": ("binding", {"binding_coverage": None}, {"binding"}),
    "binding as insert": ("binding", {"operation": "insert"}, {"subject_category"}),
    "binding with columns": ("binding", {"changed_columns": ["system_id"]}, {"changed_columns"}),
    "named creation without decision": (
        "responsibility_event",
        {"new_decision_state": None},
        {"responsibility_transition"},
    ),
    "confirmation as insert": (
        "responsibility_event",
        {"responsibility_transition": "confirmed", "new_decision_state": "confirmed"},
        {"responsibility_transition"},
    ),
    "decline after confirmation": (
        "responsibility_event",
        {
            "operation": "update",
            "responsibility_transition": "declined",
            "old_decision_state": "confirmed",
            "new_decision_state": "declined",
        },
        {"responsibility_transition"},
    ),
    "removal changing the decision": (
        "responsibility_event",
        {
            "operation": "update",
            "responsibility_transition": "removed",
            "old_decision_state": "pending",
            "new_decision_state": "confirmed",
        },
        {"responsibility_transition"},
    ),
    "unknown transition": (
        "responsibility_event",
        {"responsibility_transition": "reset"},
        {"responsibility_transition"},
    ),
    "assignment deletion": (
        "responsibility_event",
        {"operation": "delete"},
        {"subject_category", "responsibility_transition"},
    ),
    "assignment identity differs from subject": (
        "responsibility_event",
        {"subject_id": "random"},
        {"responsibility"},
    ),
    "association update": ("association", {"operation": "update"}, {"subject_category"}),
    "association without SSP": ("association", {"system_security_plan_id": None}, {"plan"}),
}


@pytest.mark.parametrize("case", sorted(SHAPE_CASES))
def test_f12_invalid_event_shapes_are_rejected(
    case: str, graph: RuntimeGraph, owner_engine: Engine
) -> None:
    bases = _Bases(graph, owner_engine)
    builder, overrides, expected = SHAPE_CASES[case]
    substitutions = {
        "random": uuid4(),
        "bound": graph.ids["implementation_id"],
        "ssp": graph.ids["ssp_id"],
        "component": graph.ids["component_id"],
    }
    resolved = {
        key: substitutions.get(value, value) if isinstance(value, str) else value
        for key, value in overrides.items()
    }
    values = getattr(bases, builder)(**resolved)
    with _owner_transaction(owner_engine) as connection:
        state, constraint = _event_rejected(connection, values)
    assert state == CHECK_VIOLATION
    assert constraint in {f"ck_participation_events_{name}" for name in expected}, constraint


def test_f12_valid_shapes_positions_and_unique_facts(
    graph: RuntimeGraph, owner_engine: Engine
) -> None:
    bases = _Bases(graph, owner_engine)
    with _owner_transaction(owner_engine) as connection:
        content = bases.common()
        _event_accepted(connection, content)
        # Database-generated timestamp; caller values are replaced.
        stored = connection.execute(
            text(f"SELECT occurred_at > now() - interval '1 minute' FROM {EVENTS} WHERE id = :id"),  # noqa: S608
            {"id": content["id"]},
        ).scalar_one()
        assert stored is True
        assert _event_rejected(connection, bases.common()) == (
            UNIQUE_VIOLATION,
            "uq_participation_events_system_position",
        )
        _event_accepted(connection, bases.binding())
        assert _event_rejected(connection, bases.binding(system_position=20)) == (
            UNIQUE_VIOLATION,
            "uq_participation_events_first_binding",
        )
        assert _event_rejected(
            connection, bases.binding(system_position=21, binding_coverage="complete")
        ) == (CHECK_VIOLATION, "trg_participation_event_binding_coverage")
        _event_accepted(connection, bases.responsibility_event())
        for position, transition, old, new in (
            (30, "confirmed", "pending", "confirmed"),
            (31, "declined", "pending", "declined"),
            (32, "removed", "pending", "pending"),
        ):
            _event_accepted(
                connection,
                bases.responsibility_event(
                    system_position=position,
                    operation="update",
                    responsibility_transition=transition,
                    old_decision_state=old,
                    new_decision_state=new,
                ),
            )
        attach = bases.association()
        _event_accepted(connection, attach)
        duplicate = {**attach, "id": uuid4(), "system_position": 40}
        assert _event_rejected(connection, duplicate) == (
            UNIQUE_VIOLATION,
            "uq_participation_events_association",
        )
        detach = {**attach, "id": uuid4(), "system_position": 41, "operation": "delete"}
        _event_accepted(connection, detach)
        assert _event_rejected(connection, {**detach, "id": uuid4(), "system_position": 42}) == (
            UNIQUE_VIOLATION,
            "uq_participation_events_association",
        )


# --- F13/F14 Immutability and confidentiality ---------------------------------------------


def test_f13_journal_rows_and_heads_cannot_be_rewritten_deleted_or_truncated(
    graph: RuntimeGraph, owner_engine: Engine
) -> None:
    bases = _Bases(graph, owner_engine)
    system = graph.ids["system_id"]
    with _owner_transaction(owner_engine) as connection:
        event = bases.common()
        _event_accepted(connection, event)
        for statement in (
            f"UPDATE {EVENTS} SET operation_label = 'systems.other' WHERE id = :id",
            f"UPDATE {EVENTS} SET occurred_at = now() WHERE id = :id",
            f"DELETE FROM {EVENTS} WHERE id = :id",
        ):
            assert _rejected(connection, statement, id=event["id"]) == (
                RESTRICT_VIOLATION,
                APPEND_ONLY,
            ), statement
        assert _rejected(connection, f"TRUNCATE {EVENTS}") == (RESTRICT_VIOLATION, APPEND_ONLY)
        assert _rejected(connection, f"DELETE FROM {HEADS} WHERE system_id = :s", s=system) == (
            FK_VIOLATION,
            "fk_participation_events_head",
        )

    with _owner_transaction(owner_engine) as connection:
        immutable = "trg_system_journal_head_immutable"
        for assignment, expected in (
            ("coverage_origin = 'complete'", immutable),
            ("tenant_id = gen_random_uuid()", immutable),
            ("system_id = gen_random_uuid()", immutable),
            ("last_position = 1", PRE_ACTIVATION),
            ("last_position = -1", PRE_ACTIVATION),
        ):
            assert _rejected(
                connection,
                f"UPDATE {HEADS} SET {assignment} WHERE system_id = :s",
                s=system,  # noqa: S608
            ) == (CHECK_VIOLATION, expected), assignment
        assert _rejected(connection, f"TRUNCATE {HEADS}")[0] == FEATURE_NOT_SUPPORTED
        assert _rejected(connection, f"TRUNCATE {HEADS} CASCADE")[0] == RESTRICT_VIOLATION
        # Complete heads cannot be created before activation, even by the owner.
        assert _rejected(
            connection,
            f"INSERT INTO {HEADS} VALUES (:t, :s, 0, 'complete')",  # noqa: S608
            t=graph.tenant_id,
            s=system,
        ) == (CHECK_VIOLATION, PRE_ACTIVATION)
        assert _rejected(
            connection,
            f"INSERT INTO {HEADS} VALUES (:t, :s, 5, 'legacy_gap')",  # noqa: S608
            t=graph.tenant_id,
            s=system,
        ) == (CHECK_VIOLATION, PRE_ACTIVATION)


@pytest.mark.parametrize("role", [RUNTIME_ROLE, PROVISIONER_ROLE])
def test_f14_business_roles_cannot_read_write_or_disable_the_journal(
    role: str, graph: RuntimeGraph, runtime_engine: Engine, provisioner_engine: Engine
) -> None:
    engine = runtime_engine if role == RUNTIME_ROLE else provisioner_engine
    system = graph.ids["system_id"]
    statements = [
        f"SELECT count(*) FROM public.{HEADS}",
        f"SELECT count(*) FROM public.{EVENTS}",
        f"SELECT 1 FROM public.{HEADS} WHERE false FOR UPDATE",
        f"INSERT INTO public.{HEADS} VALUES ('{graph.tenant_id}', '{system}', 0, 'legacy_gap')",
        f"UPDATE public.{HEADS} SET last_position = 1",
        f"DELETE FROM public.{HEADS}",
        f"TRUNCATE public.{HEADS}",
        f"DELETE FROM public.{EVENTS}",
        f"TRUNCATE public.{EVENTS}",
        f"ALTER TABLE public.{EVENTS} DISABLE TRIGGER trg_participation_event_protect",
        f"ALTER TABLE public.{HEADS} DISABLE TRIGGER ALL",
        "ALTER TABLE public.control_implementations DISABLE TRIGGER trg_implementation_provenance",
        "CREATE OR REPLACE FUNCTION public.protect_participation_event() RETURNS trigger "
        "LANGUAGE plpgsql AS $$BEGIN RETURN NEW; END$$",
        "SELECT public.require_system_journal_head()",
    ]
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            assert connection.execute(text("SELECT current_user")).scalar_one() == role
            for statement in statements:
                state, _ = _rejected(connection, statement)
                assert state == INSUFFICIENT_PRIVILEGE, statement
        finally:
            transaction.rollback()


# --- F15 Provenance protection ------------------------------------------------------------


def test_f15_provenance_is_database_supplied_and_immutable(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    runtime_engine: Engine,
    owner_engine: Engine,
) -> None:
    unbound = _unbound_implementation(runtime_session_factory, graph)
    assert (
        _scalar(
            owner_engine,
            "SELECT provenance_complete FROM control_implementations WHERE id = :i",
            i=unbound,
        )
        is False
    )
    copy = (
        "INSERT INTO control_implementations (id, tenant_id, catalog_id, revision_id, "
        "oscal_control_id, description, status, evidence_references, created_by, updated_by, "
        "created_at, updated_at, concurrency_version{extra}) SELECT gen_random_uuid(), "
        "tenant_id, catalog_id, revision_id, oscal_control_id, description, status, "
        "evidence_references, created_by, updated_by, now(), now(), 1{value} "
        "FROM control_implementations WHERE id = :i"
    )
    with runtime_engine.connect() as connection:
        transaction = connection.begin()
        try:
            for value in ("true", "false"):
                assert (
                    _rejected(
                        connection,
                        copy.format(extra=", provenance_complete", value=f", {value}"),
                        i=unbound,
                    )[0]
                    == INSUFFICIENT_PRIVILEGE
                )
            for value in ("true", "false"):
                assert (
                    _rejected(
                        connection,
                        f"UPDATE control_implementations SET provenance_complete = {value} "
                        "WHERE id = :i",
                        i=unbound,
                    )[0]
                    == INSUFFICIENT_PRIVILEGE
                )
            # Ordinary column-limited INSERT with RETURNING still works for the runtime.
            created = connection.execute(
                text(copy.format(extra="", value="") + " RETURNING provenance_complete"),
                {"i": unbound},
            ).scalar_one()
            assert created is False
        finally:
            transaction.rollback()
    with _owner_transaction(owner_engine) as connection:
        assert _rejected(
            connection, copy.format(extra=", provenance_complete", value=", true"), i=unbound
        ) == (CHECK_VIOLATION, PROVENANCE)
        for implementation in (unbound, graph.ids["implementation_id"]):
            assert _rejected(
                connection,
                "UPDATE control_implementations SET provenance_complete = true WHERE id = :i",
                i=implementation,
            ) == (CHECK_VIOLATION, PROVENANCE)
        _accepted(
            connection,
            "UPDATE control_implementations SET provenance_complete = false WHERE id = :i",
            i=unbound,
        )


# --- F16/F17 Routines ---------------------------------------------------------------------


def test_f16_f17_routines_are_owner_owned_safe_and_not_executable(owner_engine: Engine) -> None:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT p.proname, p.prosecdef, pg_get_userbyid(p.proowner) AS owner, "
                "p.proconfig, p.prosrc, p.proacl::text AS acl FROM pg_proc p "
                "WHERE p.pronamespace = 'public'::regnamespace AND p.proname = ANY(:names)"
            ),
            {"names": list(FUNCTIONS)},
        ).all()
        executable = connection.execute(
            text(
                "SELECT p.proname, r.role FROM pg_proc p "
                "CROSS JOIN unnest(ARRAY['public', :runtime, :provisioner]) r(role) "
                "WHERE p.pronamespace = 'public'::regnamespace AND p.proname = ANY(:names) "
                "AND has_function_privilege(r.role, p.oid, 'EXECUTE')"
            ),
            {"names": list(FUNCTIONS), "runtime": RUNTIME_ROLE, "provisioner": PROVISIONER_ROLE},
        ).all()
    assert {row.proname: row.prosecdef for row in rows} == FUNCTIONS
    for row in rows:
        assert row.owner == OWNER_ROLE
        assert row.proconfig == ["search_path=pg_catalog, pg_temp"]
        grantees = {entry.split("=", 1)[0] for entry in row.acl.strip("{}").split(",")}
        assert grantees == {OWNER_ROLE}  # explicit ACL without PUBLIC or business roles
        assert "EXECUTE" not in row.prosrc.upper()  # no dynamic SQL
    sources = {row.proname: row.prosrc for row in rows}
    assert "public.system_journal_heads" in sources["initialize_system_journal_head"]
    assert "public.control_implementations" in sources["protect_participation_event"]
    assert "public.implementation_responsibilities" in sources["protect_participation_event"]
    assert "public.information_systems" in sources["require_system_journal_head"]
    association = sources["verify_participation_association"]
    assert "public.system_security_plan_implementations" in association
    assert "public.participation_events" in association
    assert executable == []


# --- F21 Demo and seed --------------------------------------------------------------------


def test_f21_demo_seed_through_runtime_creates_only_legacy_history(
    runtime_session_factory: sessionmaker[Session], owner_engine: Engine
) -> None:
    from tests.test_ai_governance_demo_seed import _seed_demo

    owner = sessionmaker(bind=owner_engine, expire_on_commit=False)
    tenant = grc(owner).create_tenant("Journal seed tenant", f"js-{uuid4().hex}")
    actor = runtime_actor(runtime_session_factory, owner, tenant.id)
    assert _seed_demo(runtime_session_factory, tenant.id, actor.id).applied is True
    with owner_engine.connect() as connection:
        systems = connection.execute(
            text(
                f"SELECT h.last_position, h.coverage_origin FROM information_systems s "  # noqa: S608
                f"LEFT JOIN {HEADS} h ON h.tenant_id = s.tenant_id AND h.system_id = s.id "
                "WHERE s.tenant_id = :t"
            ),
            {"t": tenant.id},
        ).all()
        implementations = connection.execute(
            text(
                "SELECT system_id IS NOT NULL, provenance_complete FROM control_implementations "
                "WHERE tenant_id = :t"
            ),
            {"t": tenant.id},
        ).all()
    assert systems and {tuple(row) for row in systems} == {(0, "legacy_gap")}
    assert any(row[0] for row in implementations)
    assert {row[1] for row in implementations} == {False}
    assert _tenant_events(owner_engine, tenant.id) == 0


# --- F22/F23 Downgrade --------------------------------------------------------------------


def test_f22_safe_downgrade_restores_29_1c3_and_preserves_business_data(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        _populate(connection, monkeypatch, config)
        legacy_columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, legacy_columns)
        documents = _document_hashes(connection)
        command.upgrade(config, JOURNAL_HEAD)
        command.downgrade(config, ASSIGNMENT_HEAD)
        assert _columns(connection, schema) == legacy_columns
        assert _fingerprints(connection, schema, legacy_columns) == before
        assert _document_hashes(connection) == documents
        # Re-upgrade reclassifies identically (derived, idempotent classification).
        command.upgrade(config, JOURNAL_HEAD)
        assert (
            connection.execute(
                text(f"SELECT count(*) FROM {HEADS} WHERE coverage_origin = 'legacy_gap'")  # noqa: S608
            ).scalar_one()
            == 2
        )


def test_f22_downgrade_reproduces_the_exact_29_1c3_schema(db_engine: Engine) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, ASSIGNMENT_HEAD)
        fresh = _catalog(connection, schema)
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, "head")
        command.downgrade(config, ASSIGNMENT_HEAD)
        downgraded = _catalog(connection, schema)
    assert all(fresh.values())
    assert downgraded == fresh


def _plant_event(connection: Connection, graph: RuntimeGraph) -> None:
    connection.execute(
        text(
            f"INSERT INTO {EVENTS} (id, tenant_id, system_id, system_position, subject_type, "  # noqa: S608
            "subject_id, operation, event_category, actor_id, actor_kind, operation_label, "
            "changed_columns) VALUES (gen_random_uuid(), :t, :s, 1, 'information_system', :s, "
            "'update', 'content', :a, 'human', 'systems.update', ARRAY['name'])"
        ),
        {"t": graph.tenant_id, "s": graph.ids["system_id"], "a": graph.actor_id},
    )


def _with_disabled(connection: Connection, table: str, trigger: str, sql: str) -> None:
    connection.exec_driver_sql(f"ALTER TABLE {table} DISABLE TRIGGER {trigger}")
    connection.exec_driver_sql(sql)
    connection.exec_driver_sql(f"ALTER TABLE {table} ENABLE TRIGGER {trigger}")


EVIDENCE = {
    "participation event": _plant_event,
    "allocated position": lambda connection, graph: _with_disabled(
        connection,
        HEADS,
        "trg_system_journal_head_protect",
        f"UPDATE {HEADS} SET last_position = 1",
    ),
    "complete coverage origin": lambda connection, graph: _with_disabled(
        connection,
        HEADS,
        "trg_system_journal_head_protect",
        f"UPDATE {HEADS} SET coverage_origin = 'complete'",
    ),
    "complete provenance": lambda connection, graph: _with_disabled(
        connection,
        "control_implementations",
        PROVENANCE,
        "UPDATE control_implementations SET provenance_complete = true",
    ),
}


@pytest.mark.parametrize("evidence", sorted(EVIDENCE))
def test_f23_downgrade_refuses_to_destroy_journal_evidence(
    evidence: str, db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        command.upgrade(config, JOURNAL_HEAD)
        # Owner-only rehearsal fixture simulating future (post-activation) evidence.
        EVIDENCE[evidence](connection, graph)
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)
        with pytest.raises(Exception, match="Refusing to drop the participation journal"):
            command.downgrade(config, ASSIGNMENT_HEAD)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            JOURNAL_HEAD
        )
        assert _columns(connection, schema) == columns
        assert _fingerprints(connection, schema, columns) == before


# --- F24 Privilege reconciliation ---------------------------------------------------------


def test_f24_reapplied_privileges_keep_the_journal_contract_and_operations(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
) -> None:
    for _ in range(2):
        with owner_engine.begin() as connection:
            apply_privileges(connection)
    with owner_engine.connect() as connection:
        insert_columns = dict(
            connection.execute(
                text(
                    "SELECT a.attname, has_column_privilege(:r, a.attrelid, a.attnum, 'INSERT') "
                    "FROM pg_attribute a WHERE a.attrelid = 'public.control_implementations'"
                    "::regclass AND a.attnum > 0 AND NOT a.attisdropped"
                ),
                {"r": RUNTIME_ROLE},
            ).all()
        )
        table_insert = connection.execute(
            text("SELECT has_table_privilege(:r, 'public.control_implementations', 'INSERT')"),
            {"r": RUNTIME_ROLE},
        ).scalar_one()
        journal = connection.execute(
            text(
                "SELECT count(*) FROM unnest(CAST(:t AS text[])) t(name), "
                "unnest(ARRAY[:r, :p]) r(role) "
                "WHERE has_any_column_privilege(r.role, 'public.' || t.name, 'SELECT') "
                "OR has_table_privilege(r.role, 'public.' || t.name, 'INSERT')"
            ),
            {"t": list(JOURNAL_TABLES), "r": RUNTIME_ROLE, "p": PROVISIONER_ROLE},
        ).scalar_one()
    assert table_insert is False
    assert insert_columns.pop("provenance_complete") is False
    # PO decision B (c6d4a8e2f0b1): reconciliation never restores binding INSERT privileges.
    assert insert_columns.pop("system_id") is False
    assert insert_columns.pop("system_component_id") is False
    assert set(insert_columns.values()) == {True}
    assert journal == 0
    # Supported operations still work after reconciliation.
    created = SystemSecurityPlanService(lambda: runtime_session_factory.begin()).create_system(
        graph.tenant_id, graph.actor_id, **_system_kwargs("After reconciliation")
    )
    assert _head(owner_engine, created["id"]) == (graph.tenant_id, 0, "legacy_gap")
    unbound = _unbound_implementation(runtime_session_factory, graph)
    assert (
        _scalar(
            owner_engine,
            "SELECT provenance_complete FROM control_implementations WHERE id = :i",
            i=unbound,
        )
        is False
    )
