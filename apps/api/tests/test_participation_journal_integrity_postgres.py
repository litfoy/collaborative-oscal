# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c4a correction pass: structural participation-event integrity
(ADR 0029 §7; independent review findings F-01, F-02, F-03 and association identity).

Evidence classes follow ``test_participation_journal_postgres.py``: the business graph is
created by the unchanged runtime services; journal rows are **structural owner fixtures**
inside transactions that are always rolled back (no capture algorithm exists in 29.1c4a);
migration rehearsals run in isolated, rolled-back schemas.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.application.implementations import ImplementationService
from app.application.system_security_plans import SystemSecurityPlanService
from app.domain.implementations import Responsibility, ResponsibilityKind
from app.persistence.models import Base
from tests.runtime_workflow import RuntimeGraph, build_runtime_graph, grc, runtime_actor
from tests.test_actor_identity_postgres import _columns, _fingerprints, _isolated_schema
from tests.test_participation_journal_postgres import (
    ALEMBIC_INI,
    ASSIGNMENT_HEAD,
    CHECK_VIOLATION,
    EVENTS,
    FK_VIOLATION,
    HEADS,
    INTEGRITY_HEAD,
    JOURNAL_HEAD,
    ORDERING_HEAD,
    ROUTING,
    UNIQUE_VIOLATION,
    _assignment,
    _Bases,
    _event_accepted,
    _event_rejected,
    _information,
    _owner_transaction,
    _populate,
    _system_kwargs,
    _xmins,
)
from tests.test_relational_integrity_postgres import _catalog, _document_hashes
from tests.test_responsibility_assignments_postgres import _rejected

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

BINDING_COVERAGE = "trg_participation_event_binding_coverage"
ASSOCIATION = "trg_participation_event_association"
TYPED = {
    "system_component": ("system_component_id", "component"),
    "assessment_plan": ("assessment_plan_id", "assessment_plan"),
    "assessment_result": ("assessment_result_id", "assessment_result"),
}


# --- Business world (runtime services) -----------------------------------------------------


@dataclass
class _World:
    graph: RuntimeGraph
    bases: _Bases
    other_tenant: UUID
    other_actor: UUID
    other_system: UUID
    other_component: UUID
    sibling_system: UUID
    sibling_component: UUID
    second_component: UUID
    second_plan: UUID
    second_implementation: UUID
    unbound: UUID
    unbound_assignment: tuple[Any, ...]
    association: tuple[UUID, UUID, UUID, UUID]
    second_association: tuple[UUID, UUID, UUID, UUID]


def _component(service: SystemSecurityPlanService, tenant: UUID, actor: UUID, system: UUID) -> UUID:
    return service.create_component(
        tenant,
        actor,
        system,
        component_type="service",
        title=f"Probe component {uuid4().hex[:6]}",
        description="Probe component.",
        purpose=None,
        status="operational",
        status_remarks=None,
    )["id"]


@pytest.fixture
def world(runtime_session_factory: sessionmaker[Session], owner_engine: Engine) -> _World:
    runtime = runtime_session_factory
    owner = sessionmaker(bind=owner_engine, expire_on_commit=False)
    graph = build_runtime_graph(runtime, owner)
    graph.ids["member_id"] = runtime_actor(runtime, owner, graph.tenant_id).id
    tenant, actor, ids = graph.tenant_id, graph.actor_id, graph.ids
    ssp = SystemSecurityPlanService(lambda: runtime.begin())
    implementations = ImplementationService(lambda: runtime.begin())

    other_tenant = grc(owner).create_tenant("Integrity other tenant", f"ji-{uuid4().hex}")
    other_actor = runtime_actor(runtime, owner, other_tenant.id).id
    other_system = ssp.create_system(other_tenant.id, other_actor, **_system_kwargs("Other"))["id"]
    sibling_system = ssp.create_system(tenant, actor, **_system_kwargs("Sibling"))["id"]
    second_component = _component(ssp, tenant, actor, ids["system_id"])
    second_plan = ssp.create_plan(
        tenant,
        actor,
        ids["system_id"],
        catalog_id=ids["catalog_id"],
        revision_id=ids["revision_id"],
        title="Second SSP",
        control_implementation_description=None,
    )["id"]
    second = implementations.create(
        tenant,
        actor,
        ids["catalog_id"],
        ids["revision_id"],
        ids["control"],
        None,
        None,
        _information([], "Second bound implementation."),
    )
    ssp.associate_implementation(
        tenant,
        actor,
        ids["ssp_id"],
        second.id,
        second_component,
        expected_version=ssp.get_plan(tenant, ids["ssp_id"])["concurrency_version"],
        expected_implementation_version=second.concurrency_version,
    )
    unbound = implementations.create(
        tenant,
        actor,
        ids["catalog_id"],
        ids["revision_id"],
        ids["control"],
        None,
        None,
        _information(
            [Responsibility(ResponsibilityKind.PARTICIPANT, None, "Security team")],
            "Genuinely unbound implementation.",
        ),
    ).id
    with owner_engine.connect() as connection:
        associations = {
            row.implementation_id: (
                row.id,
                row.system_security_plan_id,
                row.implementation_id,
                row.system_id,
            )
            for row in connection.execute(
                text(
                    "SELECT id, system_security_plan_id, implementation_id, system_id "
                    "FROM system_security_plan_implementations WHERE tenant_id = :t"
                ),
                {"t": tenant},
            )
        }
    return _World(
        graph=graph,
        bases=_Bases(graph, owner_engine),
        other_tenant=other_tenant.id,
        other_actor=other_actor,
        other_system=other_system,
        other_component=_component(ssp, other_tenant.id, other_actor, other_system),
        sibling_system=sibling_system,
        sibling_component=_component(ssp, tenant, actor, sibling_system),
        second_component=second_component,
        second_plan=second_plan,
        second_implementation=second.id,
        unbound=unbound,
        unbound_assignment=_assignment(owner_engine, unbound),
        association=associations[ids["implementation_id"]],
        second_association=associations[second.id],
    )


# --- F-01 First-binding shape --------------------------------------------------------------


def _unbound_binding(world: _World, **overrides: Any) -> dict[str, Any]:
    values = world.bases.binding(
        system_id=None,
        system_position=None,
        implementation_id=world.unbound,
        subject_id=world.unbound,
    )
    values.update(overrides)
    return values


def test_f01r_unbound_first_binding_without_system_or_position_is_rejected(
    world: _World, owner_engine: Engine
) -> None:
    """Critical review case: a genuinely unbound implementation (no durable binding), so the
    routing trigger compares NULL with NULL and cannot reject the fabricated binding."""
    with owner_engine.connect() as connection:
        bound = connection.execute(
            text("SELECT system_id FROM control_implementations WHERE id = :i"),
            {"i": world.unbound},
        ).scalar_one()
    assert bound is None
    with _owner_transaction(owner_engine) as connection:
        assert _event_rejected(connection, _unbound_binding(world)) == (
            CHECK_VIOLATION,
            "ck_participation_events_binding",
        )
        # The unique first-binding identity of the implementation was not consumed.
        assert (
            connection.execute(
                text(f"SELECT count(*) FROM {EVENTS} WHERE implementation_id = :i"),  # noqa: S608
                {"i": world.unbound},
            ).scalar_one()
            == 0
        )


def test_f01r_first_binding_shape_and_routing_are_complete(
    world: _World, owner_engine: Engine
) -> None:
    bases = world.bases
    cases = {
        "unbound, without System": (
            _unbound_binding(world, system_position=2),
            {"binding", "position"},
        ),
        "without position": (bases.binding(system_position=None), {"binding", "position"}),
        "non-positive position": (bases.binding(system_position=0), {"position"}),
        "negative position": (bases.binding(system_position=-1), {"position"}),
        "without coverage consequence": (bases.binding(binding_coverage=None), {"binding"}),
        "subject differs from implementation": (
            bases.binding(subject_id=world.second_implementation),
            {"implementation"},
        ),
        "without implementation": (
            bases.binding(implementation_id=None),
            {"implementation", "routing"},
        ),
        "as insert": (bases.binding(operation="insert"), {"subject_category"}),
        "as delete": (bases.binding(operation="delete"), {"subject_category"}),
    }
    with _owner_transaction(owner_engine) as connection:
        for label, (values, expected) in cases.items():
            state, constraint = _event_rejected(connection, values)
            assert state == CHECK_VIOLATION, label
            assert constraint in {f"ck_participation_events_{name}" for name in expected}, (
                label,
                constraint,
            )
        # Route inconsistent with the durable binding (trigger, before any CHECK): a bound
        # implementation without or with another System, an unbound one with a System.
        for values in (
            bases.binding(system_id=None, system_position=None),
            bases.binding(system_id=world.sibling_system),
            _unbound_binding(world, system_id=world.graph.ids["system_id"], system_position=2),
        ):
            assert _event_rejected(connection, values) == (CHECK_VIOLATION, ROUTING)
        # Coverage other than the one derived from the (pre-activation: incomplete)
        # implementation provenance, including complete coverage.
        for coverage in ("complete", "partial"):
            assert _event_rejected(connection, bases.binding(binding_coverage=coverage)) == (
                CHECK_VIOLATION,
                BINDING_COVERAGE,
            )
        # The valid structural fixture is still accepted, exactly once.
        _event_accepted(connection, bases.binding())
        assert _event_rejected(connection, bases.binding(system_position=60)) == (
            UNIQUE_VIOLATION,
            "uq_participation_events_first_binding",
        )


def test_f01r_ordinary_unbound_implementation_activity_stays_valid(
    world: _World, owner_engine: Engine
) -> None:
    bases = world.bases
    assignment_id, kind, role, user_id = world.unbound_assignment
    unrouted = {"system_id": None, "system_position": None}
    with _owner_transaction(owner_engine) as connection:
        for operation, columns in (("insert", []), ("update", ["description", "status"])):
            _event_accepted(
                connection,
                bases.common(
                    **unrouted,
                    implementation_id=world.unbound,
                    subject_type="control_implementation",
                    subject_id=world.unbound,
                    operation=operation,
                    changed_columns=columns,
                    operation_label=f"implementations.{operation}",
                ),
            )
        _event_accepted(
            connection,
            bases.responsibility_event(
                **unrouted,
                implementation_id=world.unbound,
                subject_id=assignment_id,
                responsibility_id=assignment_id,
                assignment_kind=kind,
                assignment_role=role,
                assignee_user_id=user_id,
                new_decision_state=None,
            ),
        )


# --- F-02 Subject routing integrity --------------------------------------------------------


def _subject_ids(world: _World) -> dict[str, UUID]:
    ids = world.graph.ids
    return {
        "system_component": ids["component_id"],
        "assessment_plan": ids["ap_id"],
        "assessment_result": ids["ar_id"],
    }


def _subject_event(
    world: _World, subject_type: str, subject_id: UUID, *, typed: bool = True, **overrides: Any
) -> dict[str, Any]:
    values = world.bases.common(
        subject_type=subject_type,
        subject_id=subject_id,
        changed_columns=["description"],
        operation_label=f"{subject_type}s.update",
    )
    if typed:
        values[TYPED[subject_type][0]] = subject_id
    values.update(overrides)
    return values


@pytest.mark.parametrize("subject_type", sorted(TYPED))
def test_f02r_untyped_subject_references_are_rejected(
    subject_type: str, world: _World, owner_engine: Engine
) -> None:
    """Review reproduction: only ``subject_id`` identifies the subject, so a valid head alone
    would otherwise accept nonexistent, foreign-tenant and other-System subjects."""
    constraint = f"ck_participation_events_{TYPED[subject_type][1]}"
    foreign = {
        "nonexistent subject": uuid4(),
        "subject of a sibling System": world.sibling_component,
        "subject of another tenant": world.other_component,
        "valid subject without typed reference": _subject_ids(world)[subject_type],
    }
    with _owner_transaction(owner_engine) as connection:
        for label, subject_id in foreign.items():
            values = _subject_event(world, subject_type, subject_id, typed=False)
            assert _event_rejected(connection, values) == (CHECK_VIOLATION, constraint), label


@pytest.mark.parametrize("subject_type", sorted(TYPED))
def test_f02r_typed_subject_references_are_tenant_and_system_scoped(
    subject_type: str, world: _World, owner_engine: Engine
) -> None:
    column, suffix = TYPED[subject_type]
    subject = _subject_ids(world)[subject_type]
    fk = (FK_VIOLATION, f"fk_participation_events_{suffix}")
    check = (CHECK_VIOLATION, f"ck_participation_events_{suffix}")
    other_route = {
        "tenant_id": world.other_tenant,
        "actor_id": world.other_actor,
        "system_id": world.other_system,
    }
    cases: dict[str, tuple[dict[str, Any], tuple[str, str]]] = {
        "nonexistent subject": (_subject_event(world, subject_type, uuid4()), fk),
        "subject routed through another tenant": (
            _subject_event(world, subject_type, subject, **other_route),
            fk,
        ),
        "subject routed to a sibling System": (
            _subject_event(world, subject_type, subject, system_id=world.sibling_system),
            fk,
        ),
        "typed reference differs from the subject": (
            _subject_event(world, subject_type, subject, **{column: uuid4()}),
            check,
        ),
        "typed reference on an unrelated subject": (
            world.bases.common(**{column: subject}),
            check,
        ),
    }
    if subject_type == "system_component":
        cases["component of a sibling System"] = (
            _subject_event(world, subject_type, world.sibling_component),
            fk,
        )
        cases["component of another tenant"] = (
            _subject_event(world, subject_type, world.other_component),
            fk,
        )
        cases["another component of the same System"] = (
            _subject_event(world, subject_type, subject, **{column: world.second_component}),
            check,
        )
    with _owner_transaction(owner_engine) as connection:
        for label, (values, expected) in cases.items():
            assert _event_rejected(connection, values) == expected, label
        # The valid subject in its own tenant and System is accepted.
        _event_accepted(connection, _subject_event(world, subject_type, subject))
        stored = connection.execute(
            text(f"SELECT {column} FROM {EVENTS} WHERE subject_id = :s"),  # noqa: S608
            {"s": subject},
        ).scalar_one()
        assert stored == subject


def test_f02r_typed_references_are_exclusive_to_their_subject_type(
    world: _World, owner_engine: Engine
) -> None:
    ids = _subject_ids(world)
    with _owner_transaction(owner_engine) as connection:
        for subject_type, (column, _suffix) in TYPED.items():
            for other_type, (other_column, other_suffix) in TYPED.items():
                if other_type == subject_type:
                    continue
                values = _subject_event(world, subject_type, ids[subject_type])
                values[other_column] = ids[other_type]
                assert _event_rejected(connection, values) == (
                    CHECK_VIOLATION,
                    f"ck_participation_events_{other_suffix}",
                ), (subject_type, other_column)
            for builder in ("binding", "responsibility_event", "association"):
                values = getattr(world.bases, builder)(**{column: ids[subject_type]})
                state, constraint = _event_rejected(connection, values)
                assert state == CHECK_VIOLATION, (builder, column)
                assert constraint == f"ck_participation_events_{TYPED[subject_type][1]}", (
                    builder,
                    constraint,
                )


# --- F-03 Changed-columns validation -------------------------------------------------------


CHANGED_COLUMNS: list[tuple[str, Any, bool]] = [
    ("two identifiers", ["description", "status"], True),
    ("single identifier", ["name"], True),
    ("digits and underscores", ["security_sensitivity_level", "x1"], True),
    ("comma inside one element", ["description,status"], False),
    ("comma inside a later element", ["name", "status,description"], False),
    ("empty identifier", [""], False),
    ("empty identifier after a valid one", ["name", ""], False),
    ("NULL element", ["name", None], False),
    ("leading space", [" name"], False),
    ("trailing space", ["name "], False),
    ("embedded line break", ["name\nstatus"], False),
    ("trailing line break", ["name\n"], False),
    ("upper case", ["Name"], False),
    ("leading digit", ["1name"], False),
    ("hyphen", ["system-boundary"], False),
    ("free text", ["changed the name"], False),
    ("bookkeeping updated_at", ["updated_at"], False),
    ("bookkeeping updated_by with content", ["description", "updated_by"], False),
    ("bookkeeping concurrency_version", ["concurrency_version"], False),
    ("multidimensional", [["name"], ["status"]], False),
    ("empty update", [], False),
    # PO decision A: a set of identifiers; order is free, repetition is not.
    ("order description, status", ["description", "status"], True),
    ("order status, description", ["status", "description"], True),
    ("prefix-sharing identifiers", ["status", "status_reason"], True),
    ("suffix-sharing identifiers", ["reason_status", "status"], True),
    ("embedded identifier", ["ab", "b"], True),
    ("adjacent duplicate", ["description", "description"], False),
    ("separated duplicate", ["description", "status", "description"], False),
    ("trailing duplicate", ["name", "status", "title", "status"], False),
    ("duplicate bookkeeping identifier", ["updated_at", "updated_at"], False),
    ("duplicate bookkeeping with content", ["description", "updated_by", "updated_by"], False),
    ("duplicate alongside malformed element", ["name", "name", "status,description"], False),
]


@pytest.mark.parametrize(
    ("columns", "accepted"),
    [pytest.param(columns, accepted, id=label) for label, columns, accepted in CHANGED_COLUMNS],
)
def test_f03r_changed_columns_are_validated_per_element(
    columns: Any, accepted: bool, world: _World, owner_engine: Engine
) -> None:
    values = world.bases.common(changed_columns=columns)
    with _owner_transaction(owner_engine) as connection:
        if accepted:
            _event_accepted(connection, values)
        else:
            assert _event_rejected(connection, values) == (
                CHECK_VIOLATION,
                "ck_participation_events_changed_columns",
            )


def test_f03r_changed_columns_semantics_by_category_are_preserved(
    world: _World, owner_engine: Engine
) -> None:
    bases = world.bases
    with _owner_transaction(owner_engine) as connection:
        # Content INSERT and DELETE may carry an empty list; non-content events carry none.
        _event_accepted(connection, bases.common(operation="insert", changed_columns=[]))
        _event_accepted(
            connection, bases.common(system_position=2, operation="delete", changed_columns=[])
        )
        for builder in ("binding", "responsibility_event", "association"):
            for columns in ([], ["description"]):
                assert _event_rejected(
                    connection, getattr(bases, builder)(changed_columns=columns)
                ) == (CHECK_VIOLATION, "ck_participation_events_changed_columns"), builder
        assert _event_rejected(
            connection, bases.common(system_position=3, changed_columns=None)
        ) == (CHECK_VIOLATION, "ck_participation_events_changed_columns")
        # Non-canonical array bounds are not a plain list of identifiers.
        sql = (
            f"INSERT INTO {EVENTS} (id, tenant_id, system_id, system_position, subject_type, "  # noqa: S608
            "subject_id, operation, event_category, actor_id, actor_kind, operation_label, "
            "changed_columns) VALUES (gen_random_uuid(), :t, :s, 4, 'information_system', :s, "
            "'update', 'content', :a, 'human', 'systems.update', "
            "CAST('[0:1]={name,status}' AS text[]))"
        )
        assert _rejected(
            connection,
            sql,
            t=world.graph.tenant_id,
            s=world.graph.ids["system_id"],
            a=world.graph.actor_id,
        ) == (CHECK_VIOLATION, "ck_participation_events_changed_columns")


# --- Association identity ------------------------------------------------------------------


def _association(
    world: _World, association: tuple[UUID, UUID, UUID, UUID], position: int, **overrides: Any
) -> dict[str, Any]:
    association_id, plan, implementation, system = association
    values = world.bases.association(
        subject_id=association_id,
        system_security_plan_id=plan,
        implementation_id=implementation,
        system_id=system,
        system_position=position,
    )
    values.update(overrides)
    return values


def test_association_events_identify_one_consistent_association(
    world: _World, owner_engine: Engine
) -> None:
    first, second = world.association, world.second_association
    mismatch = (CHECK_VIOLATION, ASSOCIATION)
    with _owner_transaction(owner_engine) as connection:
        # Attach must describe an existing association exactly (captured from NEW, §7).
        assert _event_rejected(connection, _association(world, first, 70, subject_id=uuid4())) == (
            mismatch
        )
        assert (
            _event_rejected(
                connection,
                _association(world, first, 71, system_security_plan_id=world.second_plan),
            )
            == mismatch
        )
        assert (
            _event_rejected(
                connection,
                _association(world, first, 72, implementation_id=world.second_implementation),
            )
            == mismatch
        )
        _event_accepted(connection, _association(world, first, 73))
        # Detach must describe the same association as its captured attach.
        for label, overrides in {
            "different SSP": {"system_security_plan_id": world.second_plan},
            "different implementation": {"implementation_id": world.second_implementation},
        }.items():
            assert (
                _event_rejected(
                    connection, _association(world, first, 74, operation="delete", **overrides)
                )
                == mismatch
            ), label
        _event_accepted(connection, _association(world, first, 75, operation="delete"))
        for operation in ("insert", "delete"):
            assert _event_rejected(
                connection, _association(world, first, 76, operation=operation)
            ) == (UNIQUE_VIOLATION, "uq_participation_events_association")

        # Legacy association: a detach without captured attach is legitimate (no fabricated
        # history), but its identity can never be attached again afterwards.
        _event_accepted(connection, _association(world, second, 77, operation="delete"))
        assert _event_rejected(connection, _association(world, second, 78)) == mismatch


def test_association_detach_must_follow_attach_in_system_journal_order(
    world: _World, owner_engine: Engine
) -> None:
    """Ordering authority is the System-local journal position (ADR 0029 §7, §10), never the
    observation timestamp: a detach recorded later (later ``occurred_at``) but positioned
    before the recorded attach of the same association is rejected."""
    first, second = world.association, world.second_association
    order = (CHECK_VIOLATION, ASSOCIATION)
    with _owner_transaction(owner_engine) as connection:
        _event_accepted(connection, _association(world, first, 90))
        for position in (89, 1):
            detach = _association(world, first, position, operation="delete")
            assert _event_rejected(connection, detach) == order, position
        _event_accepted(connection, _association(world, first, 91, operation="delete"))
        stored = connection.execute(
            text(
                f"SELECT operation, system_position FROM {EVENTS} "  # noqa: S608
                "WHERE subject_id = :s ORDER BY system_position"
            ),
            {"s": first[0]},
        ).all()
        assert [tuple(row) for row in stored] == [("insert", 90), ("delete", 91)]

        # Legacy detach without captured attach stays valid; no attach can follow it — neither
        # a reattachment (later position) nor a fabricated earlier attach (earlier position).
        _event_accepted(connection, _association(world, second, 95, operation="delete"))
        for position in (94, 96):
            assert _event_rejected(connection, _association(world, second, position)) == order, (
                position
            )


def test_association_verification_does_not_use_observation_timestamps(
    owner_engine: Engine,
) -> None:
    with owner_engine.connect() as connection:
        source = connection.execute(
            text(
                "SELECT prosrc FROM pg_proc WHERE proname = 'verify_participation_association' "
                "AND pronamespace = 'public'::regnamespace"
            )
        ).scalar_one()
    assert "occurred_at" not in source
    assert "system_position" in source


def test_association_check_runs_after_relational_constraints(
    world: _World, owner_engine: Engine
) -> None:
    """The association trigger does not mask relational evidence: FK and CHECK violations of
    the event keep their precise constraint names."""
    first = world.association
    with _owner_transaction(owner_engine) as connection:
        assert _event_rejected(
            connection, _association(world, first, 80, system_security_plan_id=uuid4())
        ) == (FK_VIOLATION, "fk_participation_events_plan")
        assert _event_rejected(
            connection, _association(world, first, 81, system_security_plan_id=None)
        ) == (CHECK_VIOLATION, "ck_participation_events_plan")


# --- Migration c6d4a8e2f0b1 ----------------------------------------------------------------


def test_single_head_preserves_the_integrity_revision_chain() -> None:
    script = ScriptDirectory.from_config(Config(str(ALEMBIC_INI)))
    head = script.get_current_head()  # Rejects a branched migration graph.
    assert head is not None
    ancestors = {revision.revision for revision in script.iterate_revisions(head, "base")}
    assert ORDERING_HEAD in ancestors
    assert script.get_revision(ORDERING_HEAD).down_revision == INTEGRITY_HEAD
    assert script.get_revision(INTEGRITY_HEAD).down_revision == JOURNAL_HEAD
    assert script.get_revision(JOURNAL_HEAD).down_revision == ASSIGNMENT_HEAD


def _business_columns(connection: Connection, schema: str) -> dict[str, list[str]]:
    return {
        table: names
        for table, names in _columns(connection, schema).items()
        if table not in (HEADS, EVENTS)
    }


def _business_state(
    connection: Connection, schema: str, columns: dict[str, list[str]]
) -> tuple[Any, ...]:
    return (
        _fingerprints(connection, schema, columns),
        _document_hashes(connection),
        _xmins(connection),
    )


@pytest.mark.parametrize("start", [ASSIGNMENT_HEAD, JOURNAL_HEAD])
def test_populated_upgrade_preserves_business_data_and_classification(
    start: str, db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Upgrade from the 29.1c4a predecessor and from the committed foundation: every
    pre-existing business column, document hash and row version (xmin) is unchanged."""
    with _isolated_schema(db_engine) as (connection, config, schema):
        _populate(connection, monkeypatch, config)
        command.upgrade(config, start)
        columns = _business_columns(connection, schema)
        before = _business_state(connection, schema, columns)
        heads: list[tuple[Any, ...]] = []
        if start == JOURNAL_HEAD:
            heads = [
                tuple(row)
                for row in connection.execute(
                    text(f"SELECT * FROM {HEADS} ORDER BY system_id")  # noqa: S608
                )
            ]
            assert len(heads) == 2
        command.upgrade(config, INTEGRITY_HEAD)
        assert _business_state(connection, schema, columns) == before
        after = connection.execute(
            text(
                "SELECT h.tenant_id, h.system_id, h.last_position, h.coverage_origin "
                f"FROM {HEADS} h "  # noqa: S608
                "JOIN information_systems s ON s.tenant_id = h.tenant_id AND s.id = h.system_id "
                "ORDER BY h.system_id"
            )
        ).all()
        assert len(after) == 2 and {(row[2], row[3]) for row in after} == {(0, "legacy_gap")}
        if heads:
            assert [tuple(row) for row in after] == heads
        assert connection.execute(text(f"SELECT count(*) FROM {EVENTS}")).scalar_one() == 0  # noqa: S608
        assert (
            connection.execute(
                text("SELECT count(*) FROM control_implementations WHERE provenance_complete")
            ).scalar_one()
            == 0
        )


def test_clean_installation_matches_the_orm_metadata(db_engine: Engine) -> None:
    """Alembic and SQLAlchemy declare the same participation-event schema and the same
    ``assessment_results`` unique parent keys (its other migration-only CHECKs predate
    29.1c4a and are outside this comparison)."""
    query = (
        "SELECT conrelid::regclass::text || ' ' || conname || ' ' || pg_get_constraintdef(oid) "
        "FROM pg_constraint WHERE connamespace = to_regnamespace(:s) AND contype <> 'p' "
        "AND (conrelid::regclass::text = :events "
        "OR (conrelid::regclass::text = 'assessment_results' AND contype = 'u'))"
    )
    index_query = (
        "SELECT indexname || ' ' || indexdef FROM pg_indexes "
        "WHERE schemaname = :s AND tablename = :events AND indexname NOT LIKE 'pk\\_%' "
        "AND indexname NOT LIKE '%\\_pkey'"
    )
    snapshots = []
    for create in ("alembic", "orm"):
        with _isolated_schema(db_engine) as (connection, config, schema):
            if create == "alembic":
                command.upgrade(config, "head")
            else:
                Base.metadata.create_all(connection)
            params = {"s": schema, "events": EVENTS}
            snapshots.append(
                (
                    sorted(connection.execute(text(query), params).scalars()),
                    sorted(
                        row.replace(f'"{schema}".', "").replace(f"{schema}.", "")
                        for row in connection.execute(text(index_query), params).scalars()
                    ),
                    _columns(connection, schema)[EVENTS],
                )
            )
    alembic, orm = snapshots
    assert alembic == orm


def _plant(connection: Connection, values: dict[str, Any]) -> None:
    names = ", ".join(values)
    placeholders = ", ".join(f":{name}" for name in values)
    connection.execute(text(f"INSERT INTO {EVENTS} ({names}) VALUES ({placeholders})"), values)  # noqa: S608


def test_preflight_rejects_incompatible_foundation_events_without_repair(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        command.upgrade(config, JOURNAL_HEAD)
        ids = graph.ids
        tenant, system, actor = graph.tenant_id, ids["system_id"], graph.actor_id
        component = connection.execute(
            text("SELECT id FROM system_components WHERE system_id = :s LIMIT 1"), {"s": system}
        ).scalar_one()
        copy = connection.execute(
            text(
                "INSERT INTO system_security_plans (id, tenant_id, system_id, catalog_id, "
                "revision_id, title, control_implementation_description, created_by, "
                "updated_by, created_at, updated_at, concurrency_version) SELECT "
                "gen_random_uuid(), tenant_id, system_id, catalog_id, revision_id, 'Copy', NULL, "
                "created_by, updated_by, created_at, updated_at, 1 FROM system_security_plans "
                "WHERE id = :p RETURNING id"
            ),
            {"p": ids["ssp_id"]},
        ).scalar_one()
        base = {
            "tenant_id": tenant,
            "system_id": system,
            "actor_id": actor,
            "actor_kind": "human",
            "operation_label": "probe.fixture",
        }
        planted = {
            "first_binding_unrouted": {
                **base,
                "id": uuid4(),
                "system_id": None,
                "system_position": None,
                "implementation_id": ids["unbound_id"],
                "subject_type": "control_implementation",
                "subject_id": ids["unbound_id"],
                "operation": "update",
                "event_category": "first_binding",
                "binding_coverage": "gap",
            },
            "changed_columns_malformed": {
                **base,
                "id": uuid4(),
                "system_position": 1,
                "subject_type": "information_system",
                "subject_id": system,
                "operation": "update",
                "event_category": "content",
                "changed_columns": ["description,status"],
            },
            "subject_without_typed_reference": {
                **base,
                "id": uuid4(),
                "system_position": 2,
                "subject_type": "system_component",
                "subject_id": component,
                "operation": "update",
                "event_category": "content",
                "changed_columns": ["component"],
            },
        }
        association = uuid4()
        association_events = [uuid4(), uuid4()]
        for event in planted.values():
            _plant(connection, event)
        for event_id, position, plan in zip(
            association_events, (3, 4), (ids["ssp_id"], copy), strict=True
        ):
            _plant(
                connection,
                {
                    **base,
                    "id": event_id,
                    "system_position": position,
                    "implementation_id": ids["implementation_id"],
                    "subject_type": "system_security_plan_implementation",
                    "subject_id": association,
                    "operation": "insert" if position == 3 else "delete",
                    "event_category": "association",
                    "system_security_plan_id": plan,
                },
            )
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)
        messages = []
        for _ in range(2):
            with pytest.raises(Exception, match="preflight failed") as error:
                command.upgrade(config, INTEGRITY_HEAD)
            messages.append(str(error.value))
        assert messages[0] == messages[1]
        for code, event in planted.items():
            assert f"[data] {code} ({EVENTS}): " in messages[0], code
            assert str(event["id"]) in messages[0], code
        assert f"[data] association_identity_inconsistent ({EVENTS}): " in messages[0]
        assert all(str(event_id) in messages[0] for event_id in association_events)
        assert str(association) not in messages[0]  # findings list event IDs only
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            JOURNAL_HEAD
        )
        assert _columns(connection, schema) == columns
        assert _fingerprints(connection, schema, columns) == before


OBSERVED = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)


def _plant_observed(connection: Connection, values: dict[str, Any], occurred_at: datetime) -> None:
    """Rehearsal-only fixture with a chosen observation timestamp: the protect trigger
    otherwise replaces ``occurred_at`` with ``clock_timestamp()``. Only that trigger is
    bypassed (the association verification still runs) and it is re-enabled at once."""
    connection.exec_driver_sql(
        f"ALTER TABLE {EVENTS} DISABLE TRIGGER trg_participation_event_protect"
    )
    _plant(connection, {**values, "occurred_at": occurred_at})
    connection.exec_driver_sql(
        f"ALTER TABLE {EVENTS} ENABLE TRIGGER trg_participation_event_protect"
    )


def _plant_association_pair(
    connection: Connection,
    graph: RuntimeGraph,
    attach: tuple[int, datetime],
    detach: tuple[int, datetime],
) -> tuple[UUID, dict[str, dict[str, Any]]]:
    """Record attach, then detach, of the graph's real SSP association (positions and
    observation timestamps as given)."""
    ids = graph.ids
    association = connection.execute(
        text(
            "SELECT id FROM system_security_plan_implementations WHERE tenant_id = :t "
            "AND system_security_plan_id = :p AND implementation_id = :i"
        ),
        {"t": graph.tenant_id, "p": ids["ssp_id"], "i": ids["implementation_id"]},
    ).scalar_one()
    planted: dict[str, dict[str, Any]] = {}
    for operation, (position, observed) in (("insert", attach), ("delete", detach)):
        planted[operation] = {
            "id": uuid4(),
            "tenant_id": graph.tenant_id,
            "system_id": ids["system_id"],
            "system_position": position,
            "actor_id": graph.actor_id,
            "actor_kind": "human",
            "operation_label": "probe.fixture",
            "implementation_id": ids["implementation_id"],
            "subject_type": "system_security_plan_implementation",
            "subject_id": association,
            "operation": operation,
            "event_category": "association",
            "system_security_plan_id": ids["ssp_id"],
        }
        _plant_observed(connection, planted[operation], observed)
    return association, planted


# --- Migration e8b2f4c6d0a3 (association ordering by System position) ----------------------


@pytest.mark.parametrize(
    ("attach", "detach", "consistent"),
    [
        pytest.param((3, OBSERVED), (4, OBSERVED), True, id="identical timestamps"),
        pytest.param(
            (3, OBSERVED), (4, OBSERVED - timedelta(hours=1)), True, id="clock moved backwards"
        ),
        pytest.param(
            (4, OBSERVED), (3, OBSERVED + timedelta(hours=1)), False, id="detach positioned first"
        ),
        pytest.param(
            (4, OBSERVED), (3, OBSERVED), False, id="detach positioned first, same timestamp"
        ),
    ],
)
def test_association_preflight_orders_by_system_position_not_occurred_at(
    attach: tuple[int, datetime],
    detach: tuple[int, datetime],
    consistent: bool,
    db_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        command.upgrade(config, INTEGRITY_HEAD)
        # The published c6d4a8e2f0b1 verification accepts the inverted pair (the defect).
        association, planted = _plant_association_pair(connection, graph, attach, detach)
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)
        catalog = _catalog(connection, schema)
        if consistent:
            command.upgrade(config, ORDERING_HEAD)
            version = ORDERING_HEAD
        else:
            with pytest.raises(Exception, match="ordering preflight failed") as error:
                command.upgrade(config, ORDERING_HEAD)
            message = str(error.value)
            assert f"[data] association_detach_not_after_attach ({EVENTS}): " in message
            assert all(str(event["id"]) in message for event in planted.values())
            assert "[schema]" not in message
            assert _catalog(connection, schema) == catalog  # nothing was changed
            version = INTEGRITY_HEAD
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            version
        )
        rows = connection.execute(
            text(
                f"SELECT operation, system_position, occurred_at FROM {EVENTS} "  # noqa: S608
                "WHERE subject_id = :s ORDER BY operation"
            ),
            {"s": association},
        ).all()
        assert [tuple(row) for row in rows] == [
            ("delete", detach[0], detach[1]),
            ("insert", attach[0], attach[1]),
        ]  # evidence is never rewritten
        assert _fingerprints(connection, schema, columns) == before


@pytest.mark.parametrize(
    ("drift", "finding"),
    [
        (
            "CREATE OR REPLACE FUNCTION verify_participation_association() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$",
            "function verify_participation_association differs from its expected definition",
        ),
        (
            f"ALTER TABLE {EVENTS} DISABLE TRIGGER trg_participation_event_association",
            f"prerequisite trigger {EVENTS}.trg_participation_event_association is not enabled",
        ),
        (
            f"DROP TRIGGER trg_participation_event_association ON {EVENTS}",
            f"prerequisite trigger {EVENTS}.trg_participation_event_association is missing",
        ),
    ],
)
def test_ordering_preflight_reports_schema_drift(
    drift: str, finding: str, db_engine: Engine
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, INTEGRITY_HEAD)
        connection.exec_driver_sql(drift)
        catalog = _catalog(connection, schema)
        with pytest.raises(Exception, match="ordering preflight failed") as error:
            command.upgrade(config, ORDERING_HEAD)
        assert f"[schema] {finding}" in str(error.value)
        assert _catalog(connection, schema) == catalog


def test_ordering_revision_keeps_function_privileges_and_downgrades_exactly(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, INTEGRITY_HEAD)
        fresh = _catalog(connection, schema)
    privileges = (
        "SELECT pg_get_userbyid(p.proowner), p.proacl::text, p.prosecdef, p.proconfig::text "
        "FROM pg_proc p WHERE p.proname = 'verify_participation_association' "
        "AND p.pronamespace = to_regnamespace(:schema)"
    )
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        command.upgrade(config, INTEGRITY_HEAD)
        before = tuple(connection.execute(text(privileges), {"schema": schema}).one())
        command.upgrade(config, ORDERING_HEAD)
        assert tuple(connection.execute(text(privileges), {"schema": schema}).one()) == before
        acl = str(before[1])
        assert before[1] is not None  # NULL would mean the default PUBLIC EXECUTE
        assert before[2] is False  # SECURITY INVOKER
        assert not any(entry.startswith("=") for entry in acl.strip("{}").split(","))  # no PUBLIC
        # Recorded facts survive a downgrade (only a structural guarantee is removed).
        association, _ = _plant_association_pair(connection, graph, (3, OBSERVED), (4, OBSERVED))
        command.downgrade(config, INTEGRITY_HEAD)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            INTEGRITY_HEAD
        )
        assert (
            connection.execute(
                text(f"SELECT count(*) FROM {EVENTS} WHERE subject_id = :s"),  # noqa: S608
                {"s": association},
            ).scalar_one()
            == 2
        )
        assert tuple(connection.execute(text(privileges), {"schema": schema}).one()) == before
        downgraded = _catalog(connection, schema)
    assert all(fresh.values())
    assert downgraded == fresh  # exact c6d4a8e2f0b1 function definition restored


def test_ordering_downgrade_refuses_on_function_drift(db_engine: Engine) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, ORDERING_HEAD)
        connection.exec_driver_sql(
            "CREATE OR REPLACE FUNCTION verify_participation_association() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END; $$"
        )
        catalog = _catalog(connection, schema)
        with pytest.raises(Exception, match="Refusing to restore the previous association"):
            command.downgrade(config, INTEGRITY_HEAD)
        assert _catalog(connection, schema) == catalog
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            ORDERING_HEAD
        )


@pytest.mark.parametrize(
    ("drift", "finding"),
    [
        (
            f"ALTER TABLE {EVENTS} DROP CONSTRAINT ck_participation_events_binding",
            f"prerequisite constraint {EVENTS}.ck_participation_events_binding is missing",
        ),
        (
            f"ALTER TABLE {EVENTS} ADD COLUMN assessment_plan_id uuid",
            f"column {EVENTS}.assessment_plan_id already exists",
        ),
        (
            "ALTER TABLE assessment_results ADD CONSTRAINT uq_assessment_results_system "
            "UNIQUE (tenant_id, id, system_id)",
            "constraint assessment_results.uq_assessment_results_system already exists",
        ),
    ],
)
def test_integrity_preflight_reports_schema_drift(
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


def test_downgrade_restores_the_exact_foundation_schema(db_engine: Engine) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, JOURNAL_HEAD)
        fresh = _catalog(connection, schema)
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, "head")
        command.downgrade(config, JOURNAL_HEAD)
        downgraded = _catalog(connection, schema)
    assert all(fresh.values())
    assert downgraded == fresh


def test_downgrade_refuses_to_discard_journal_evidence(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        graph = _populate(connection, monkeypatch, config)
        command.upgrade(config, INTEGRITY_HEAD)
        _plant(
            connection,
            {
                "id": uuid4(),
                "tenant_id": graph.tenant_id,
                "system_id": graph.ids["system_id"],
                "system_position": 1,
                "subject_type": "information_system",
                "subject_id": graph.ids["system_id"],
                "operation": "update",
                "event_category": "content",
                "actor_id": graph.actor_id,
                "actor_kind": "human",
                "operation_label": "systems.update",
                "changed_columns": ["name"],
            },
        )
        columns = _columns(connection, schema)
        before = _fingerprints(connection, schema, columns)
        with pytest.raises(Exception, match="Refusing to remove the participation-event"):
            command.downgrade(config, JOURNAL_HEAD)
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            INTEGRITY_HEAD
        )
        assert _columns(connection, schema) == columns
        assert _fingerprints(connection, schema, columns) == before
