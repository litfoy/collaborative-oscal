# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c1 PostgreSQL evidence: actor kind, identity assurance and resolution.

Runtime behaviour runs on ``oscal_runtime`` connections; the owner credential is used only
for fixtures that the runtime must not be able to create (technical rows, assurance) and
for independent read-back. Migration rehearsals run in isolated, rolled-back schemas.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from collaborative_oscal_oscal.catalog_index import canonical_json_sha256
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

import tests.runtime_workflow as runtime_workflow
from app.domain.identity.models import (
    TECHNICAL_ACTOR_ISSUER,
    ActorKind,
    IdentityAssurance,
    ReservedIdentityError,
    UserIdentity,
)
from app.persistence.command_boundary import acquire_installation_gate
from app.persistence.identity import SQLIdentityRepository, SQLMembershipRepository
from tests.database_role_harness import run_synchronized

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

ROOT = Path(__file__).resolve().parents[3]
ISSUER = "https://issuer.example.test"
PREVIOUS_HEAD = "b7e3d9a1c5f2"
CLASSIFICATION_HEAD = "c8d1e4f7a2b9"
DOCUMENT_VERSION_TABLES = (
    "system_security_plan_versions",
    "assessment_plan_versions",
)


def _resolve(
    factory: sessionmaker[Session],
    subject: str,
    display_name: str | None = "Example",
    email: str | None = None,
    issuer: str = ISSUER,
) -> UserIdentity:
    with factory.begin() as session:
        return SQLIdentityRepository(session).get_or_create(
            issuer=issuer, subject=subject, display_name=display_name, email=email
        )


def _row(owner: sessionmaker[Session], identity_id: UUID) -> Any:
    with owner.begin() as session:
        return session.execute(
            text(
                "SELECT id, issuer, subject, display_name, email, created_at, updated_at, "
                "actor_kind, identity_assurance, xmin::text AS xmin "
                "FROM user_identities WHERE id = :id"
            ),
            {"id": identity_id},
        ).one()


def _sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


def _insert_technical(owner_cleanup: Any, subject: str | None = None) -> UUID:
    identity_id = uuid4()
    with owner_cleanup.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO user_identities (id, issuer, subject, display_name, email, "
                "created_at, updated_at, actor_kind) VALUES (:id, :issuer, :subject, "
                "'Technical', NULL, now(), now(), 'technical')"
            ),
            {
                "id": identity_id,
                "issuer": TECHNICAL_ACTOR_ISSUER,
                "subject": subject or f"test-technical-{uuid4()}",
            },
        )
    owner_cleanup.add(
        "technical identity",
        lambda connection: connection.execute(
            text("DELETE FROM user_identities WHERE id = :id"), {"id": identity_id}
        ),
    )
    return identity_id


# --- Resolution ---------------------------------------------------------------------------


def test_new_identity_is_human_unattested_and_unchanged_claims_do_not_write(
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
) -> None:
    subject = f"resolve-{uuid4()}"
    created = _resolve(runtime_session_factory, subject)
    assert (created.actor_kind, created.identity_assurance) == (
        ActorKind.HUMAN,
        IdentityAssurance.UNATTESTED,
    )
    assert not created.attested_distinct_person
    before = _row(owner_session_factory, created.id)
    assert (before.actor_kind, before.identity_assurance) == ("human", "unattested")

    again = _resolve(runtime_session_factory, subject)
    assert again == created
    assert _row(owner_session_factory, created.id) == before  # same xmin: no UPDATE at all

    changed = _resolve(runtime_session_factory, subject, "Renamed", "renamed@example.test")
    after = _row(owner_session_factory, created.id)
    assert (changed.id, changed.display_name, changed.email) == (
        created.id,
        "Renamed",
        "renamed@example.test",
    )
    assert after.xmin != before.xmin
    assert after.updated_at > before.updated_at
    assert (after.issuer, after.subject, after.created_at) == (
        before.issuer,
        before.subject,
        before.created_at,
    )
    assert (after.actor_kind, after.identity_assurance) == ("human", "unattested")


@pytest.mark.parametrize("assurance", ["distinct", "ambiguous"])
def test_resolution_never_changes_administratively_set_assurance(
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    assurance: str,
) -> None:
    identity = _resolve(runtime_session_factory, f"assured-{uuid4()}")
    with owner_session_factory.begin() as session:
        session.execute(
            text("UPDATE user_identities SET identity_assurance = :a WHERE id = :id"),
            {"a": assurance, "id": identity.id},
        )
    resolved = _resolve(
        runtime_session_factory, identity.subject, "New display", "new@example.test"
    )
    assert resolved.identity_assurance == IdentityAssurance(assurance)
    assert resolved.attested_distinct_person is (assurance == "distinct")
    assert _row(owner_session_factory, identity.id).identity_assurance == assurance


@pytest.mark.parametrize("issuer", [TECHNICAL_ACTOR_ISSUER, "URN:Collaborative-OSCAL:Technical"])
def test_repository_never_resolves_technical_identities(
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    owner_cleanup: Any,
    issuer: str,
) -> None:
    subject = f"test-technical-{uuid4()}"
    technical_id = _insert_technical(owner_cleanup, subject)
    before = _row(owner_session_factory, technical_id)
    with pytest.raises(ReservedIdentityError):
        _resolve(runtime_session_factory, subject, issuer=issuer)
    assert _row(owner_session_factory, technical_id) == before
    with owner_session_factory.begin() as session:
        assert (
            session.execute(
                text("SELECT count(*) FROM user_identities WHERE lower(issuer) = :i"),
                {"i": TECHNICAL_ACTOR_ISSUER},
            ).scalar_one()
            >= 1
        )
        assert (
            session.execute(
                text("SELECT count(*) FROM user_identities WHERE subject = :s"), {"s": subject}
            ).scalar_one()
            == 1
        )


def test_concurrent_first_resolution_creates_exactly_one_identity(
    runtime_engine: Engine, owner_session_factory: sessionmaker[Session]
) -> None:
    subject = f"concurrent-{uuid4()}"
    factory = sessionmaker(bind=runtime_engine, expire_on_commit=False)

    def worker(barrier: threading.Barrier) -> UserIdentity:
        with factory.begin() as session:
            session.execute(text("SET LOCAL lock_timeout = '5s'"))
            barrier.wait()
            return SQLIdentityRepository(session).get_or_create(
                issuer=ISSUER, subject=subject, display_name="Concurrent", email=None
            )

    first, second = run_synchronized(worker, worker)
    assert first.id == second.id
    assert first.actor_kind is ActorKind.HUMAN
    with owner_session_factory.begin() as session:
        assert (
            session.execute(
                text("SELECT count(*) FROM user_identities WHERE issuer = :i AND subject = :s"),
                {"i": ISSUER, "s": subject},
            ).scalar_one()
            == 1
        )


# --- Runtime privileges and relational invariants -----------------------------------------


@pytest.mark.parametrize(
    ("sql", "sqlstate"),
    [
        (
            "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at, "
            "actor_kind) VALUES (:id, :issuer, :subject, now(), now(), 'human')",
            "42501",
        ),
        (
            "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at, "
            "identity_assurance) VALUES (:id, :issuer, :subject, now(), now(), 'distinct')",
            "42501",
        ),
        (
            "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at) "
            "VALUES (:id, 'urn:collaborative-oscal:technical', :subject, now(), now())",
            "23514",
        ),
        (
            "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at) "
            "VALUES (:id, 'URN:Collaborative-OSCAL:technical', :subject, now(), now())",
            "23514",
        ),
        ("UPDATE user_identities SET identity_assurance = 'distinct' WHERE id = :id", "42501"),
        ("UPDATE user_identities SET actor_kind = 'technical' WHERE id = :id", "42501"),
        ("UPDATE user_identities SET issuer = :issuer WHERE id = :id", "42501"),
        ("UPDATE user_identities SET subject = :subject WHERE id = :id", "42501"),
    ],
)
def test_runtime_cannot_write_classification_keys_or_reserved_issuer(
    runtime_session_factory: sessionmaker[Session], sql: str, sqlstate: str
) -> None:
    existing = _resolve(runtime_session_factory, f"privileges-{uuid4()}")
    parameters = {"id": existing.id if "UPDATE" in sql else uuid4(), "issuer": ISSUER}
    parameters["subject"] = f"other-{uuid4()}"
    with pytest.raises(DBAPIError) as raised:
        with runtime_session_factory.begin() as session:
            session.execute(text(sql), parameters)
    assert _sqlstate(raised.value) == sqlstate


@pytest.mark.parametrize(
    ("issuer", "kind", "assurance"),
    [
        (ISSUER, "technical", "unattested"),  # technical needs the reserved issuer
        (TECHNICAL_ACTOR_ISSUER.upper(), "technical", "unattested"),  # exact issuer only
        (TECHNICAL_ACTOR_ISSUER, "human", "unattested"),  # reserved issuer is technical-only
        ("Urn:Collaborative-Oscal:Technical", "human", "unattested"),
        (TECHNICAL_ACTOR_ISSUER, "technical", "distinct"),  # no personal assurance
        (TECHNICAL_ACTOR_ISSUER, "technical", "ambiguous"),
        (ISSUER, "service", "unattested"),  # closed kind set
        (ISSUER, "human", "verified"),  # closed assurance set
    ],
)
def test_classification_checks_hold_for_every_role(
    owner_session_factory: sessionmaker[Session], issuer: str, kind: str, assurance: str
) -> None:
    with pytest.raises(DBAPIError) as raised:
        with owner_session_factory.begin() as session:
            session.execute(
                text(
                    "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at, "
                    "actor_kind, identity_assurance) VALUES (:id, :issuer, :subject, now(), "
                    "now(), :kind, :assurance)"
                ),
                {
                    "id": uuid4(),
                    "issuer": issuer,
                    "subject": f"check-{uuid4()}",
                    "kind": kind,
                    "assurance": assurance,
                },
            )
    assert _sqlstate(raised.value) == "23514"


@pytest.mark.parametrize(
    "assignment",
    [
        "id = gen_random_uuid()",
        "issuer = 'https://other.example.test'",
        "subject = subject || '-changed'",
        "actor_kind = 'technical', issuer = 'urn:collaborative-oscal:technical'",
    ],
)
def test_identity_keys_and_kind_are_immutable_even_for_the_owner(
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    assignment: str,
) -> None:
    identity = _resolve(runtime_session_factory, f"immutable-{uuid4()}")
    with pytest.raises(DBAPIError, match="immutable"):
        with owner_session_factory.begin() as session:
            session.execute(
                text(f"UPDATE user_identities SET {assignment} WHERE id = :id"),  # noqa: S608
                {"id": identity.id},
            )
    assert _row(owner_session_factory, identity.id).subject == identity.subject


def test_technical_identity_cannot_become_human(
    owner_session_factory: sessionmaker[Session], owner_cleanup: Any
) -> None:
    technical_id = _insert_technical(owner_cleanup)
    with pytest.raises(DBAPIError, match="immutable"):
        with owner_session_factory.begin() as session:
            session.execute(
                text(
                    "UPDATE user_identities SET actor_kind = 'human', "
                    "issuer = 'https://issuer.example.test' WHERE id = :id"
                ),
                {"id": technical_id},
            )
    assert _row(owner_session_factory, technical_id).actor_kind == "technical"


# --- Migration rehearsal on populated legacy state ----------------------------------------


@contextmanager
def _isolated_schema(engine: Engine) -> Iterator[tuple[Connection, Config, str]]:
    schema = f"actor_identity_{uuid4().hex}"
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            connection.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
            config = Config(str(ROOT / "alembic.ini"))
            config.attributes["connection"] = connection
            yield connection, config, schema
        finally:
            transaction.rollback()


def _columns(connection: Connection, schema: str) -> dict[str, list[str]]:
    rows = connection.execute(
        text(
            "SELECT c.table_name, c.column_name FROM information_schema.columns c "
            "JOIN information_schema.tables t ON t.table_schema = c.table_schema "
            "AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE' "
            "WHERE c.table_schema = :schema AND c.table_name <> 'alembic_version' "
            "ORDER BY c.table_name, c.ordinal_position"
        ),
        {"schema": schema},
    ).all()
    columns: dict[str, list[str]] = {}
    for table, column in rows:
        columns.setdefault(table, []).append(column)
    return columns


def _fingerprints(
    connection: Connection, schema: str, columns: dict[str, list[str]]
) -> dict[str, tuple[int, str]]:
    result: dict[str, tuple[int, str]] = {}
    for table, names in columns.items():
        projection = ", ".join(f'"{name}"' for name in names)
        count, digest = connection.execute(
            text(
                "SELECT count(*), md5(coalesce(string_agg(r::text, E'\\n' ORDER BY r::text), "
                f'\'\')) FROM (SELECT {projection} FROM "{schema}"."{table}") r'  # noqa: S608
            )
        ).one()
        result[table] = (count, digest)
    return result


def _document_hashes(connection: Connection) -> dict[str, list[tuple[str, str, str]]]:
    return {
        table: [
            (str(row.id), row.content_sha256, canonical_json_sha256(row.document))
            for row in connection.execute(
                text(f"SELECT id, content_sha256, document FROM {table} ORDER BY id")  # noqa: S608
            )
        ]
        for table in DOCUMENT_VERSION_TABLES
    }


def _populate_with_business_graph(
    connection: Connection, monkeypatch: pytest.MonkeyPatch
) -> runtime_workflow.RuntimeGraph:
    """Create a real tenant graph (published SSP and AP versions) in the isolated schema."""
    acquire_installation_gate(connection)
    joined = sessionmaker(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )

    def actor(runtime: Any, owner: Any, tenant_id: UUID) -> UserIdentity:
        with runtime.begin() as session:
            identity = SQLIdentityRepository(session).get_or_create(
                issuer=ISSUER, subject=f"legacy-{uuid4()}", display_name="Legacy", email=None
            )
        with owner.begin() as session:
            SQLMembershipRepository(session).assign(
                tenant_id=tenant_id, user_id=identity.id, role="catalog_editor", status="active"
            )
        return identity

    monkeypatch.setattr(runtime_workflow, "runtime_actor", actor)
    return runtime_workflow.build_runtime_graph(joined, joined)


def test_migration_preserves_populated_legacy_state(
    db_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        # Populate with the current ORM (head schema), then return to the legacy schema. The
        # downgraded schema is identical to a fresh b7e3d9a1c5f2 installation (asserted by
        # test_relational_integrity_postgres.py::test_downgrade_reproduces_the_exact_
        # historical_schema), so the upgrade below is the actual historical path.
        command.upgrade(config, "head")
        graph = _populate_with_business_graph(connection, monkeypatch)
        connection.execute(
            text(
                "INSERT INTO user_identities (id, issuer, subject, display_name, email, "
                "created_at, updated_at) VALUES (:id, :issuer, 'second', 'Second', "
                "'second@example.test', '2020-01-01T00:00:00Z', '2021-01-01T00:00:00Z')"
            ),
            {"id": uuid4(), "issuer": ISSUER},
        )
        # Return to the pre-29.1c1 schema with the populated data: the legacy state.
        command.downgrade(config, PREVIOUS_HEAD)
        legacy_columns = _columns(connection, schema)
        assert "actor_kind" not in legacy_columns["user_identities"]
        before = _fingerprints(connection, schema, legacy_columns)
        documents_before = _document_hashes(connection)
        assert all(documents_before[table] for table in DOCUMENT_VERSION_TABLES)
        assert before["user_identities"][0] >= 2
        assert before["tenant_memberships"][0] >= 1

        command.upgrade(config, CLASSIFICATION_HEAD)

        # Every pre-existing column of every table is byte-for-byte unchanged.
        assert _fingerprints(connection, schema, legacy_columns) == before
        assert _document_hashes(connection) == documents_before
        classified = connection.execute(
            text(
                "SELECT actor_kind, identity_assurance, count(*) FROM user_identities "
                "GROUP BY actor_kind, identity_assurance"
            )
        ).all()
        assert [tuple(row) for row in classified] == [
            ("human", "unattested", before["user_identities"][0])
        ]
        actor = connection.execute(
            text("SELECT actor_kind FROM user_identities WHERE id = :id"),
            {"id": graph.actor_id},
        ).scalar_one()
        assert actor == "human"


@pytest.mark.parametrize(
    ("setup", "finding"),
    [
        (
            [
                "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at) "
                "VALUES (gen_random_uuid(), 'URN:Collaborative-OSCAL:Technical', 's', now(), "
                "now())"
            ],
            "reserved technical issuer",
        ),
        (
            [
                "ALTER TABLE user_identities DROP CONSTRAINT uq_user_identities_issuer_subject",
                "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at) "
                "VALUES (gen_random_uuid(), 'https://i.test', 'dup', now(), now()), "
                "(gen_random_uuid(), 'https://i.test', 'dup', now(), now())",
            ],
            "duplicate issuer/subject pairs",
        ),
    ],
)
def test_preflight_fails_closed_without_repair(
    db_engine: Engine, setup: list[str], finding: str
) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, PREVIOUS_HEAD)
        for statement in setup:
            connection.execute(text(statement))
        identities_before = _fingerprints(
            connection, schema, {"user_identities": _columns(connection, schema)["user_identities"]}
        )
        with pytest.raises(Exception, match=finding):
            command.upgrade(config, CLASSIFICATION_HEAD)
        assert "actor_kind" not in _columns(connection, schema)["user_identities"]
        assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == (
            PREVIOUS_HEAD
        )
        assert (
            _fingerprints(
                connection,
                schema,
                {"user_identities": _columns(connection, schema)["user_identities"]},
            )
            == identities_before
        )


@pytest.mark.parametrize(
    "row",
    [
        "(gen_random_uuid(), 'urn:collaborative-oscal:technical', 'demo-seed', now(), now(), "
        "'technical', 'unattested')",
        "(gen_random_uuid(), 'https://i.test', 'attested', now(), now(), 'human', 'distinct')",
    ],
)
def test_downgrade_refuses_to_discard_classification(db_engine: Engine, row: str) -> None:
    with _isolated_schema(db_engine) as (connection, config, schema):
        command.upgrade(config, CLASSIFICATION_HEAD)
        connection.execute(
            text(
                "INSERT INTO user_identities (id, issuer, subject, created_at, updated_at, "
                f"actor_kind, identity_assurance) VALUES {row}"
            )
        )
        with pytest.raises(Exception, match="Refusing to drop identity classification"):
            command.downgrade(config, PREVIOUS_HEAD)
        assert "actor_kind" in _columns(connection, schema)["user_identities"]


def test_resolution_does_not_take_or_wait_for_the_installation_gate(
    runtime_engine: Engine,
    owner_engine: Engine,
    owner_session_factory: sessionmaker[Session],
) -> None:
    subject = f"ungated-{uuid4()}"
    factory = sessionmaker(bind=runtime_engine, expire_on_commit=False)
    with owner_engine.connect() as holder:
        transaction = holder.begin()
        try:
            acquire_installation_gate(holder)

            def resolve(display_name: str) -> UserIdentity:
                with factory.begin() as session:
                    session.execute(text("SET LOCAL lock_timeout = '2s'"))
                    identity = SQLIdentityRepository(session).get_or_create(
                        issuer=ISSUER, subject=subject, display_name=display_name, email=None
                    )
                    gate_locks = session.execute(
                        text(
                            "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() "
                            "AND locktype = 'advisory'"
                        )
                    ).scalar_one()
                    assert gate_locks == 0
                    return identity

            created = resolve("While gated")  # insert path
            unchanged = resolve("While gated")  # lookup-only path
            renamed = resolve("Renamed while gated")  # conditional update path
        finally:
            transaction.rollback()
    assert created.id == unchanged.id == renamed.id
    assert _row(owner_session_factory, created.id).display_name == "Renamed while gated"
