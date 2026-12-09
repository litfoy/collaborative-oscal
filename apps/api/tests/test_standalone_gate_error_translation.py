# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""TB-ADR29-08: command error translation for standalone gate setup failures.

Database errors raised while a standalone ``gated_session`` or ``SQLAlchemyUnitOfWork``
configures its transaction bounds or acquires the installation gate must receive the same
command translation as errors raised later in the command: known rollbacks become
``RetryableCommandRollback`` (retried only as a whole command by ``run_command``), timeouts
become ``CommandTimeout``; other errors propagate unchanged. Server-side errors are injected
on the real ``oscal_runtime`` business connection.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from app.application.catalog_import import CatalogImportMetadata, CatalogImportService
from app.persistence import command_boundary
from app.persistence.command_boundary import (
    CommandTimeout,
    InstallationGateTimeout,
    RetryableCommandRollback,
    connection_holds_installation_gate,
    run_command,
    snapshot_read_transaction,
)
from app.persistence.models import CatalogRecord
from app.persistence.repositories import SQLAlchemyUnitOfWork
from tests.runtime_workflow import RuntimeGraph
from tests.test_command_boundary import LIMITS, _gate_available, hold_gate
from tests.test_command_contract_hardening import (
    SAMPLE_CATALOG,
    _profile,
    _update_profile,
    graph,  # noqa: F401 - fixture
    standalone_limits,  # noqa: F401 - fixture
)

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

_RAISE = "DO $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = '{code}'; END $$"
# (SQLSTATE condition name, SQLSTATE, expected command error or None for "unchanged")
_ELIGIBLE = [
    ("serialization_failure", "40001", RetryableCommandRollback),
    ("deadlock_detected", "40P01", RetryableCommandRollback),
    ("query_canceled", "57014", CommandTimeout),
    ("lock_not_available", "55P03", CommandTimeout),
]


def _inject(
    monkeypatch: pytest.MonkeyPatch, stage: str, code: str, failures: int = 1
) -> list[dict[str, Any]]:
    """Raise a server-side error during standalone setup ``failures`` times.

    ``configure``: before the transaction bounds are set (gate not yet taken).
    ``gate``: after the real gate was acquired on the business connection.
    """
    attempts: list[dict[str, Any]] = []
    name = "configure_command_transaction" if stage == "configure" else "acquire_installation_gate"
    original = getattr(command_boundary, name)

    def wrapper(connection: Connection, *args: Any, **kwargs: Any) -> Any:
        result = None if stage == "configure" else original(connection, *args, **kwargs)
        attempts.append(
            {
                "xid": connection.execute(text("SELECT txid_current()")).scalar_one(),
                "gated": connection_holds_installation_gate(connection),
            }
        )
        if len(attempts) <= failures:
            connection.execute(text(_RAISE.format(code=code)))
        return original(connection, *args, **kwargs) if stage == "configure" else result

    monkeypatch.setattr(command_boundary, name, wrapper)
    return attempts


def _catalogs(factory: sessionmaker[Session], tenant_id: Any, name: str) -> int:
    with snapshot_read_transaction(factory) as session:
        return session.scalar(
            select(func.count())
            .select_from(CatalogRecord)
            .where(CatalogRecord.tenant_id == tenant_id, CatalogRecord.name == name)
        )


def _import(factory: sessionmaker[Session], graph: RuntimeGraph, name: str):  # noqa: F811
    importer = CatalogImportService(lambda: SQLAlchemyUnitOfWork(factory))
    return importer.import_catalog(
        graph.tenant_id,
        SAMPLE_CATALOG.read_bytes(),
        metadata=CatalogImportMetadata(catalog_name=name),
    )


# --- gated_session (standalone service write) ---------------------------------------------


@pytest.mark.parametrize("stage", ["configure", "gate"])
@pytest.mark.parametrize(("condition", "sqlstate", "expected"), _ELIGIBLE)
def test_gated_session_translates_setup_errors_rolls_back_and_releases_the_gate(
    graph: RuntimeGraph,  # noqa: F811
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    condition: str,
    sqlstate: str,
    expected: type[Exception],
) -> None:
    before = _profile(graph, runtime_session_factory)
    attempts = _inject(monkeypatch, stage, condition)
    with pytest.raises(expected) as raised:
        _update_profile(runtime_session_factory.begin, graph, before, "Never written")
    assert raised.value.sqlstate == sqlstate
    assert isinstance(raised.value.__cause__, DBAPIError)
    assert len(attempts) == 1  # single attempt: no retry inside the standalone command
    assert attempts[0]["gated"] is (stage == "gate")
    assert _gate_available(owner_engine)
    after = _profile(graph, runtime_session_factory)
    assert (after.title, after.concurrency_version) == (before.title, before.concurrency_version)


@pytest.mark.parametrize("stage", ["configure", "gate"])
def test_gated_session_setup_rollback_is_retried_only_as_a_whole_command(
    graph: RuntimeGraph,  # noqa: F811
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    from app.application.profiles import ProfileService

    before = _profile(graph, runtime_session_factory)
    attempts = _inject(monkeypatch, stage, "deadlock_detected", failures=1)
    service = ProfileService(runtime_session_factory.begin)
    updated = run_command(
        lambda: service.update(graph.tenant_id, before.id, before.concurrency_version,
                               "Retried", None, "d", list(before.imports)),
        limits=LIMITS,
        name="test.setup_retry",
    )  # fmt: skip
    assert len(attempts) == 2
    assert attempts[0]["xid"] != attempts[1]["xid"]  # a fresh transaction per attempt
    # The original expected token was used by the successful attempt: exactly one increment.
    assert updated.concurrency_version == before.concurrency_version + 1
    assert _profile(graph, runtime_session_factory).title == "Retried"
    assert _gate_available(owner_engine)


def test_gated_session_non_eligible_setup_error_is_unchanged(
    graph: RuntimeGraph,  # noqa: F811
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _profile(graph, runtime_session_factory)
    attempts = _inject(monkeypatch, "gate", "division_by_zero", failures=5)
    with pytest.raises(DBAPIError) as raised:
        run_command(
            lambda: _update_profile(runtime_session_factory.begin, graph, before, "No"),
            limits=LIMITS,
            name="test.setup_not_eligible",
        )
    assert command_boundary.sqlstate_of(raised.value) == "22012"
    assert len(attempts) == 1  # never retried
    assert _gate_available(owner_engine)


def test_gated_session_gate_timeout_behaviour_is_unchanged(
    graph: RuntimeGraph,  # noqa: F811
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    standalone_limits,  # noqa: F811
) -> None:
    standalone_limits(
        command_boundary.CommandLimits(
            gate_timeout_ms=200,
            lock_timeout_ms=200,
            statement_timeout_ms=5_000,
            transaction_timeout_ms=10_000,
            max_attempts=3,
        )
    )
    before = _profile(graph, runtime_session_factory)
    with hold_gate(owner_engine):
        with pytest.raises(InstallationGateTimeout) as raised:
            _update_profile(runtime_session_factory.begin, graph, before, "Timed out")
    assert isinstance(raised.value.__cause__, DBAPIError)
    assert not isinstance(raised.value, CommandTimeout)
    assert _profile(graph, runtime_session_factory).concurrency_version == (
        before.concurrency_version
    )


# --- SQLAlchemyUnitOfWork (raw session factory) -------------------------------------------


@pytest.mark.parametrize("stage", ["configure", "gate"])
@pytest.mark.parametrize(("condition", "sqlstate", "expected"), _ELIGIBLE)
def test_unit_of_work_translates_setup_errors_rolls_back_and_releases_the_gate(
    graph: RuntimeGraph,  # noqa: F811
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    condition: str,
    sqlstate: str,
    expected: type[Exception],
) -> None:
    name = f"uow-setup-{uuid4()}"
    attempts = _inject(monkeypatch, stage, condition)
    with pytest.raises(expected) as raised:
        _import(runtime_session_factory, graph, name)
    assert raised.value.sqlstate == sqlstate
    assert len(attempts) == 1
    assert _gate_available(owner_engine)
    assert _catalogs(runtime_session_factory, graph.tenant_id, name) == 0


@pytest.mark.parametrize("stage", ["configure", "gate"])
def test_unit_of_work_setup_rollback_is_retried_only_as_a_whole_command(
    graph: RuntimeGraph,  # noqa: F811
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
) -> None:
    name = f"uow-setup-retry-{uuid4()}"
    attempts = _inject(monkeypatch, stage, "serialization_failure", failures=1)
    result = run_command(
        lambda: _import(runtime_session_factory, graph, name),
        limits=LIMITS,
        name="test.uow_setup_retry",
    )
    assert len(attempts) == 2
    assert attempts[0]["xid"] != attempts[1]["xid"]
    assert result.created
    assert _catalogs(runtime_session_factory, graph.tenant_id, name) == 1
    assert _gate_available(owner_engine)


def test_unit_of_work_non_eligible_setup_error_is_unchanged(
    graph: RuntimeGraph,  # noqa: F811
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = f"uow-setup-plain-{uuid4()}"
    _inject(monkeypatch, "configure", "division_by_zero", failures=5)
    with pytest.raises(DBAPIError) as raised:
        _import(runtime_session_factory, graph, name)
    assert command_boundary.sqlstate_of(raised.value) == "22012"
    assert _gate_available(owner_engine)
    assert _catalogs(runtime_session_factory, graph.tenant_id, name) == 0
