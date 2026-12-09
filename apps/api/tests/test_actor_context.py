# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Milestone 29.1c1 evidence: transaction-local actor context on ``oscal_runtime``.

The context is a trusted-writer assertion (ADR 0029 D6). These tests prove only the
transport contract: bound, transaction-local settings set after the gate, verified against
the actual PostgreSQL values, inherited by nested and joined scopes and never leaked across
transactions or pooled connections. No trigger reads the context in this milestone.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.persistence.actor_context import (
    ACTOR_ID_SETTING,
    OPERATION_SETTING,
    TENANT_ID_SETTING,
    ActorContext,
    ActorContextSubstitution,
    MalformedActorContext,
    MissingActorContext,
    establish_actor_context,
    nested_operation,
    read_actor_context,
    require_actor_context,
)
from app.persistence.command_boundary import (
    INSTALLATION_GATE_SQL,
    CommandBoundary,
    CommandLimits,
    UnsupportedTransactionContext,
    acquire_installation_gate,
    holds_installation_gate,
    run_command,
)
from app.persistence.database_roles import RUNTIME_ROLE, create_role_engine

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

LIMITS = CommandLimits(
    gate_timeout_ms=10_000,
    lock_timeout_ms=5_000,
    statement_timeout_ms=30_000,
    transaction_timeout_ms=60_000,
    max_attempts=3,
    retry_backoff_ms=0,
)
_RAW_SETTINGS = text(
    "SELECT current_setting(:a, true), current_setting(:t, true), current_setting(:o, true)"
)
_RAW_PARAMETERS = {"a": ACTOR_ID_SETTING, "t": TENANT_ID_SETTING, "o": OPERATION_SETTING}


def _context(operation: str = "test.command") -> ActorContext:
    return ActorContext(uuid4(), uuid4(), operation)


def _boundary(factory: Any, context: ActorContext | None, **kwargs: Any) -> CommandBoundary:
    return CommandBoundary(factory, LIMITS, operation="test", actor_context=context, **kwargs)


def _raw(connection: Connection) -> tuple[str | None, ...]:
    return tuple(connection.execute(_RAW_SETTINGS, _RAW_PARAMETERS).one())


def _missing(values: tuple[str | None, ...]) -> bool:
    return all(value in (None, "") for value in values)


def _gate_count(connection: Connection) -> int:
    return connection.execute(
        text(
            "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() "
            "AND locktype = 'advisory' AND granted"
        )
    ).scalar_one()


@pytest.fixture
def single_connection_engine(database_role_urls: dict[str, str]) -> Iterator[Engine]:
    engine = create_role_engine(
        database_role_urls[RUNTIME_ROLE],
        RUNTIME_ROLE,
        poolclass=QueuePool,
        pool_size=1,
        max_overflow=0,
    )
    yield engine
    engine.dispose()


@pytest.fixture
def scratch_table(owner_cleanup: Any, runtime_engine: Engine) -> str:
    """Owner-created table the runtime may write, to observe savepoint effects."""
    name = f"actor_context_probe_{uuid4().hex}"
    with owner_cleanup.engine.begin() as connection:
        connection.exec_driver_sql(f'CREATE TABLE "{name}" (label text NOT NULL)')
        connection.exec_driver_sql(f'GRANT SELECT, INSERT ON "{name}" TO {RUNTIME_ROLE}')
    owner_cleanup.add(
        "probe table", lambda connection: connection.exec_driver_sql(f'DROP TABLE "{name}"')
    )
    return name


# --- Establishment ------------------------------------------------------------------------


def test_context_is_set_after_the_gate_and_before_authorization_with_bound_values(
    runtime_engine: Engine, runtime_session_factory: sessionmaker[Session]
) -> None:
    context = _context("implementations.update")
    statements: list[tuple[str, Any]] = []

    def record(conn, cursor, statement, parameters, ctx, executemany) -> None:  # noqa: ANN001
        statements.append((statement, parameters))

    def authorize(session: Session) -> None:
        # Authorization runs inside the established context.
        assert require_actor_context(session.connection()) == context
        session.execute(text("SELECT 'authorize'"))

    event.listen(runtime_engine, "before_cursor_execute", record)
    try:
        with _boundary(runtime_session_factory, context, authorize=authorize).transaction() as s:
            assert holds_installation_gate(s)
            assert require_actor_context(s.connection()) == context
            assert _raw(s.connection()) == (
                str(context.actor_id),
                str(context.tenant_id),
                "implementations.update",
            )
    finally:
        event.remove(runtime_engine, "before_cursor_execute", record)

    texts = [statement for statement, _ in statements]
    gate = next(i for i, sql in enumerate(texts) if INSTALLATION_GATE_SQL in sql)
    setter = next(i for i, sql in enumerate(texts) if "set_config(%(actor_setting)s" in sql)
    authorization = next(i for i, sql in enumerate(texts) if "'authorize'" in sql)
    assert gate < setter < authorization
    # Values travel as bound parameters, never interpolated into SQL text.
    setter_sql, setter_parameters = statements[setter]
    assert str(context.actor_id) not in setter_sql
    assert str(context.tenant_id) not in setter_sql
    assert setter_parameters["actor_id"] == str(context.actor_id)
    assert setter_parameters["operation"] == "implementations.update"


def test_context_disappears_on_commit_rollback_and_pooled_reuse(
    single_connection_engine: Engine,
) -> None:
    factory = sessionmaker(bind=single_connection_engine, expire_on_commit=False)
    with _boundary(factory, _context()).transaction() as session:
        pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
    with single_connection_engine.connect() as connection:
        assert connection.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
        assert _missing(_raw(connection))
        assert read_actor_context(connection) is None

    with pytest.raises(RuntimeError, match="after context"):
        with _boundary(factory, _context()).transaction():
            raise RuntimeError("after context")
    with single_connection_engine.connect() as connection:
        assert connection.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
        assert _missing(_raw(connection))
        assert _gate_count(connection) == 0

    # A later command without context neither sees nor invents one.
    with _boundary(factory, None).transaction() as session:
        assert read_actor_context(session.connection()) is None
        with pytest.raises(MissingActorContext):
            require_actor_context(session.connection())


def test_each_retry_attempt_establishes_the_context_afresh(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    context = _context("profiles.update")
    observed: list[tuple[int, ActorContext]] = []

    def operation() -> str:
        with _boundary(runtime_session_factory, context).transaction() as session:
            connection = session.connection()
            observed.append(
                (
                    session.execute(text("SELECT txid_current()")).scalar_one(),
                    require_actor_context(connection),
                )
            )
            if len(observed) == 1:
                session.execute(
                    text(
                        "DO $$ BEGIN RAISE EXCEPTION 'injected' "
                        "USING ERRCODE = 'serialization_failure'; END $$"
                    )
                )
            return "done"

    assert run_command(operation, limits=LIMITS, name="test.context_retry") == "done"
    assert len(observed) == 2
    assert observed[0][0] != observed[1][0]
    assert observed[0][1] == observed[1][1] == context


def test_context_requires_a_gated_transaction(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    with runtime_session_factory.begin() as session:
        with pytest.raises(UnsupportedTransactionContext):
            establish_actor_context(session.connection(), _context())
        assert _missing(_raw(session.connection()))


def test_context_is_established_only_once_per_transaction(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    first = _context()
    with _boundary(runtime_session_factory, first).transaction() as session:
        connection = session.connection()
        for replacement in (first, _context(), ActorContext(first.actor_id, uuid4(), "x.y")):
            with pytest.raises(ActorContextSubstitution):
                establish_actor_context(connection, replacement)
        assert require_actor_context(connection) == first


def test_foreign_settings_block_establishment(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    context = _context()
    # Simulate code that set a setting after the gate but before establishment.
    session = runtime_session_factory()
    try:
        with session.begin():
            connection = session.connection()
            acquire_installation_gate(connection, LIMITS)
            connection.execute(
                text("SELECT set_config(:s, :v, true)"),
                {"s": ACTOR_ID_SETTING, "v": str(uuid4())},
            )
            with pytest.raises(ActorContextSubstitution, match="foreign"):
                establish_actor_context(connection, context)
    finally:
        session.close()


@pytest.mark.parametrize(
    "values",
    [
        {"actor": "not-a-uuid", "tenant": str(uuid4()), "operation": "x.y"},
        {"actor": str(uuid4()), "tenant": str(uuid4()).upper(), "operation": "x.y"},
        {"actor": "00000000-0000-0000-0000-000000000000", "tenant": str(uuid4()), "operation": "x"},
        {"actor": str(uuid4()), "tenant": str(uuid4()), "operation": "Bad Label"},
        {"actor": str(uuid4()), "tenant": "", "operation": "x.y"},  # partial
        {"actor": "", "tenant": "", "operation": "x.y"},  # partial
    ],
)
def test_malformed_or_partial_settings_are_rejected(
    runtime_session_factory: sessionmaker[Session], values: dict[str, str]
) -> None:
    with runtime_session_factory.begin() as session:
        connection = session.connection()
        connection.execute(
            text("SELECT set_config(:a, :av, true), set_config(:t, :tv, true), "
                 "set_config(:o, :ov, true)"),
            {**_RAW_PARAMETERS, "av": values["actor"], "tv": values["tenant"],
             "ov": values["operation"]},
        )  # fmt: skip
        with pytest.raises(MalformedActorContext):
            read_actor_context(connection)
        with pytest.raises(MalformedActorContext):
            require_actor_context(connection)


def test_actual_settings_are_verified_against_the_established_context(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    context = _context()
    with _boundary(runtime_session_factory, context).transaction() as session:
        connection = session.connection()
        connection.execute(
            text("SELECT set_config(:s, :v, true)"), {"s": ACTOR_ID_SETTING, "v": str(uuid4())}
        )
        with pytest.raises(ActorContextSubstitution):
            require_actor_context(connection)


# --- Joined and nested scopes -------------------------------------------------------------


def _joined_factory(connection: Connection) -> sessionmaker[Session]:
    return sessionmaker(
        bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    )


def test_joined_boundary_inherits_and_never_substitutes_the_outer_context(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    outer = _context("outer.op")
    with _boundary(runtime_session_factory, outer).transaction() as session:
        connection = session.connection()
        joined = _joined_factory(connection)
        same = ActorContext(outer.actor_id, outer.tenant_id, "inner.op")
        with _boundary(joined, same).transaction() as inner:
            assert require_actor_context(inner.connection()) == outer
        for foreign in (
            ActorContext(uuid4(), outer.tenant_id, "outer.op"),
            ActorContext(outer.actor_id, uuid4(), "outer.op"),
        ):
            with pytest.raises(ActorContextSubstitution):
                with _boundary(joined, foreign).transaction():
                    pass  # pragma: no cover
        assert require_actor_context(connection) == outer
        assert _gate_count(connection) == 1


def test_joined_boundary_requires_an_outer_context(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    with _boundary(runtime_session_factory, None).transaction() as session:
        joined = _joined_factory(session.connection())
        with pytest.raises(MissingActorContext):
            with _boundary(joined, _context()).transaction():
                pass  # pragma: no cover
        assert read_actor_context(session.connection()) is None


def test_nested_label_is_set_inside_the_savepoint(
    runtime_engine: Engine, runtime_session_factory: sessionmaker[Session]
) -> None:
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, ctx, executemany) -> None:  # noqa: ANN001
        statements.append(statement)

    outer = _context("outer.op")
    event.listen(runtime_engine, "before_cursor_execute", record)
    try:
        with _boundary(runtime_session_factory, outer).transaction() as session:
            with nested_operation(session, "nested.ok"):
                pass
            with pytest.raises(RuntimeError):
                with nested_operation(session, "nested.failed"):
                    raise RuntimeError("nested failure")
    finally:
        event.remove(runtime_engine, "before_cursor_execute", record)

    def index(predicate: Any, start: int = 0) -> int:
        return next(i for i in range(start, len(statements)) if predicate(statements[i]))

    labels = [i for i, sql in enumerate(statements) if sql.startswith("SELECT set_config(%(op")]
    assert len(labels) == 3  # nested.ok, restore outer.op, nested.failed
    first_savepoint = index(lambda sql: sql.startswith("SAVEPOINT"))
    release = index(lambda sql: sql.startswith("RELEASE SAVEPOINT"), first_savepoint)
    assert first_savepoint < labels[0] < release < labels[1]
    second_savepoint = index(lambda sql: sql.startswith("SAVEPOINT"), release)
    rollback = index(lambda sql: sql.startswith("ROLLBACK TO SAVEPOINT"), second_savepoint)
    assert second_savepoint < labels[2] < rollback


def test_nested_operation_switches_label_and_restores_it_on_success(
    runtime_session_factory: sessionmaker[Session], scratch_table: str
) -> None:
    outer = _context("outer.op")
    with _boundary(runtime_session_factory, outer).transaction() as session:
        connection = session.connection()
        pid = connection.execute(text("SELECT pg_backend_pid()")).scalar_one()
        with nested_operation(
            session, "nested.op", actor_id=outer.actor_id, tenant_id=outer.tenant_id
        ) as nested:
            assert nested is session
            assert nested.connection() is connection
            assert require_actor_context(connection) == outer.with_operation("nested.op")
            nested.execute(
                text(f'INSERT INTO "{scratch_table}" SELECT current_setting(:o)'),  # noqa: S608
                {"o": OPERATION_SETTING},
            )
            assert _gate_count(connection) == 1
        assert require_actor_context(connection) == outer
        assert connection.execute(text("SELECT pg_backend_pid()")).scalar_one() == pid
        assert _gate_count(connection) == 1
        assert session.in_transaction()
        rows = connection.execute(text(f'SELECT label FROM "{scratch_table}"')).scalars().all()  # noqa: S608
        assert rows == ["nested.op"]


def test_nested_failure_rolls_back_only_the_savepoint_and_restores_outer_context(
    runtime_session_factory: sessionmaker[Session], scratch_table: str
) -> None:
    outer = _context("outer.op")
    with _boundary(runtime_session_factory, outer).transaction() as session:
        connection = session.connection()
        session.execute(
            text(f'INSERT INTO "{scratch_table}" SELECT current_setting(:o)'),  # noqa: S608
            {"o": OPERATION_SETTING},
        )
        with pytest.raises(RuntimeError, match="nested failure"):
            with nested_operation(session, "nested.op") as nested:
                nested.execute(
                    text(f"INSERT INTO \"{scratch_table}\" VALUES ('nested')")  # noqa: S608
                )
                raise RuntimeError("nested failure")
        assert require_actor_context(connection) == outer
        assert _raw(connection)[2] == "outer.op"
        assert _gate_count(connection) == 1
        rows = connection.execute(text(f'SELECT label FROM "{scratch_table}"')).scalars().all()  # noqa: S608
        assert rows == ["outer.op"]


def test_nested_sql_error_is_contained_by_the_savepoint(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    outer = _context("outer.op")
    with _boundary(runtime_session_factory, outer).transaction() as session:
        with pytest.raises(DBAPIError):
            with nested_operation(session, "nested.op") as nested:
                nested.execute(text("SELECT 1/0"))
        assert require_actor_context(session.connection()) == outer


def test_nested_operation_rejects_substitution_and_missing_context(
    runtime_session_factory: sessionmaker[Session],
) -> None:
    outer = _context("outer.op")
    with _boundary(runtime_session_factory, outer).transaction() as session:
        with pytest.raises(ActorContextSubstitution):
            with nested_operation(session, "nested.op", actor_id=uuid4()):
                pass  # pragma: no cover
        with pytest.raises(ActorContextSubstitution):
            with nested_operation(session, "nested.op", tenant_id=uuid4()):
                pass  # pragma: no cover
        with pytest.raises(MalformedActorContext):
            with nested_operation(session, "Not A Label"):
                pass  # pragma: no cover
        assert require_actor_context(session.connection()) == outer
    with _boundary(runtime_session_factory, None).transaction() as session:
        with pytest.raises(MissingActorContext):
            with nested_operation(session, "nested.op"):
                pass  # pragma: no cover
    with runtime_session_factory.begin() as session:
        with pytest.raises(UnsupportedTransactionContext):
            with nested_operation(session, "nested.op"):
                pass  # pragma: no cover


def test_outer_rollback_discards_nested_and_outer_settings(
    single_connection_engine: Engine,
) -> None:
    factory = sessionmaker(bind=single_connection_engine, expire_on_commit=False)
    with pytest.raises(RuntimeError, match="outer failure"):
        with _boundary(factory, _context("outer.op")).transaction() as session:
            with nested_operation(session, "nested.op"):
                pass
            raise RuntimeError("outer failure")
    with single_connection_engine.connect() as connection:
        assert _missing(_raw(connection))
        assert _gate_count(connection) == 0


# --- Isolation and failure paths ----------------------------------------------------------


def test_parallel_connections_never_observe_another_transactions_context(
    runtime_engine: Engine, runtime_session_factory: sessionmaker[Session]
) -> None:
    context = _context("outer.op")
    with _boundary(runtime_session_factory, context).transaction() as session:
        assert require_actor_context(session.connection()) == context
        with runtime_engine.connect() as other:
            assert _missing(_raw(other))
            assert read_actor_context(other) is None


@pytest.mark.parametrize("failure", ["sql_error", "statement_timeout", "invalidated"])
def test_no_context_leaks_after_failure_timeout_or_invalidation(
    single_connection_engine: Engine, failure: str
) -> None:
    factory = sessionmaker(bind=single_connection_engine, expire_on_commit=False)
    with pytest.raises(Exception):  # noqa: B017 - each failure path raises its own type
        with _boundary(factory, _context("outer.op")).transaction() as session:
            connection = session.connection()
            if failure == "sql_error":
                session.execute(text("SELECT 1/0"))
            elif failure == "statement_timeout":
                session.execute(text("SET LOCAL statement_timeout = '50ms'"))
                session.execute(text("SELECT pg_sleep(2)"))
            else:
                connection.invalidate()
                session.execute(text("SELECT 1"))
    with single_connection_engine.connect() as connection:
        assert _missing(_raw(connection))
        assert read_actor_context(connection) is None
        assert _gate_count(connection) == 0
