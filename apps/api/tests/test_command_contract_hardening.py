# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""ADR 0029 29.1b final hardening (REV-29.1b-01, REV-29.1b-02).

* Standalone service writes run as bounded READ COMMITTED commands; already-used or ungated
  caller transactions are rejected, never repaired; nested calls inherit the outer command.
* CLI and Compose seed commands retry only confirmed rollbacks, with a fresh transaction and
  gate per attempt, and never after an uncertain commit.

Business service operations use ``oscal_runtime``. The operator CLI bootstrap and the
Compose seed still use the owner credential (transitional until Package 2).
"""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, event, func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app import cli
from app.application.catalog_import import CatalogImportMetadata
from app.application.profiles import ProfileService
from app.application.services import GrcService
from app.config import Settings
from app.domain.catalogs.models import CatalogOriginType
from app.persistence import command_boundary, database
from app.persistence.command_boundary import (
    INSTALLATION_GATE_SQL,
    CommandBoundary,
    CommandLimits,
    CommandOutcomeUnknown,
    CommandRetryExhausted,
    CommandTimeout,
    InstallationGateTimeout,
    RetryableCommandRollback,
    UnsupportedTransactionContext,
    connection_holds_installation_gate,
    holds_installation_gate,
    run_command,
    snapshot_read_transaction,
)
from app.persistence.database_roles import RUNTIME_ROLE, create_role_engine
from app.persistence.identity import SQLMembershipRepository
from app.persistence.models import (
    CatalogRecord,
    CatalogRevisionRecord,
    TenantMembershipRecord,
    TenantRecord,
    UserIdentityRecord,
)
from app.persistence.profile_repository import SQLProfileRepository
from app.persistence.repositories import SQLAlchemyUnitOfWork, SQLCatalogRevisionRepository
from tests.runtime_workflow import EXAMPLES, RuntimeGraph, build_runtime_graph
from tests.test_command_boundary import (
    LIMITS,
    WAIT_SECONDS,
    _boundary,
    _gate_available,
    _joined,
    _wait_for_gate_waiter,
    hold_gate,
)

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

ROOT = Path(__file__).resolve().parents[3]
SAMPLE_CATALOG = EXAMPLES / "sample-data-handling.json"
SECRET = "0123456789abcdef" * 4
SERIALIZATION_FAILURE = (
    "DO $$ BEGIN RAISE EXCEPTION 'injected' USING ERRCODE = 'serialization_failure'; END $$"
)


@pytest.fixture
def graph(
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    owner_cleanup,
) -> RuntimeGraph:
    return build_runtime_graph(runtime_session_factory, owner_session_factory)


def _read(factory: sessionmaker[Session]):
    return lambda: snapshot_read_transaction(factory)


def _profile(graph: RuntimeGraph, factory: sessionmaker[Session]):
    return ProfileService(_read(factory)).get(graph.tenant_id, graph.ids["profile_id"])


def _update_profile(scope, graph: RuntimeGraph, before, title: str):
    return ProfileService(scope).update(
        graph.tenant_id,
        before.id,
        before.concurrency_version,
        title,
        None,
        "d",
        list(before.imports),
    )


def _advisory_locks(session: Session) -> int:
    return session.execute(
        text("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() AND locktype='advisory'")
    ).scalar_one()


@pytest.fixture
def standalone_limits(monkeypatch: pytest.MonkeyPatch):
    def install(limits: CommandLimits) -> CommandLimits:
        monkeypatch.setattr(command_boundary, "_standalone_limits", lambda: limits)
        return limits

    return install


# --- REV-29.1b-01: standalone service command contract -------------------------------------


def test_standalone_service_write_is_a_bounded_read_committed_command(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    runtime_engine: Engine,
    standalone_limits,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    standalone_limits(
        CommandLimits(
            gate_timeout_ms=1_500,
            lock_timeout_ms=1_200,
            statement_timeout_ms=20_000,
            transaction_timeout_ms=40_000,
            max_attempts=3,
        )
    )
    before = _profile(graph, runtime_session_factory)
    observed: dict[str, Any] = {}
    original_get = SQLProfileRepository.get

    def spy(self, tenant_id, profile_id, *, lock=False):
        if lock:
            observed["state"] = tuple(
                self._session.execute(
                    text(
                        "SELECT current_setting('transaction_isolation'), "
                        "current_setting('lock_timeout'), current_setting('statement_timeout'), "
                        "current_setting('transaction_timeout')"
                    )
                ).one()
            )
            observed["gated"] = holds_installation_gate(self._session)
            observed["locks"] = _advisory_locks(self._session)
        return original_get(self, tenant_id, profile_id, lock=lock)

    monkeypatch.setattr(SQLProfileRepository, "get", spy)
    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany) -> None:
        statements.append(statement)

    event.listen(runtime_engine, "before_cursor_execute", capture)
    try:
        updated = _update_profile(runtime_session_factory.begin, graph, before, "Standalone")
    finally:
        event.remove(runtime_engine, "before_cursor_execute", capture)

    assert observed == {
        "state": ("read committed", "1200ms", "20s", "40s"),
        "gated": True,
        "locks": 1,
    }
    # Bounds first (no table access), then the gate, then lock_timeout narrowed; nothing else
    # precedes the gate and no second gate statement follows.
    assert statements[0].startswith("SELECT set_config('lock_timeout'")
    assert statements[1] == INSTALLATION_GATE_SQL
    assert statements[2].startswith("SELECT set_config('lock_timeout'")
    assert statements.count(INSTALLATION_GATE_SQL) == 1
    assert updated.concurrency_version == before.concurrency_version + 1
    assert _profile(graph, runtime_session_factory).title == "Standalone"


def test_standalone_service_gate_wait_is_bounded_and_has_no_effects(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    standalone_limits,
) -> None:
    standalone_limits(
        CommandLimits(
            gate_timeout_ms=200,
            lock_timeout_ms=200,
            statement_timeout_ms=5_000,
            transaction_timeout_ms=10_000,
            max_attempts=3,
        )
    )
    before = _profile(graph, runtime_session_factory)
    with hold_gate(owner_engine):
        started = time.monotonic()
        with pytest.raises(InstallationGateTimeout):
            _update_profile(runtime_session_factory.begin, graph, before, "Timed out")
        elapsed = time.monotonic() - started
    assert 0.15 <= elapsed < 5
    after = _profile(graph, runtime_session_factory)
    assert (after.title, after.concurrency_version) == (before.title, before.concurrency_version)


def test_standalone_service_statement_timeout_rolls_back_and_releases_the_gate(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    standalone_limits,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    standalone_limits(
        CommandLimits(
            gate_timeout_ms=500,
            lock_timeout_ms=500,
            statement_timeout_ms=1_000,
            transaction_timeout_ms=5_000,
            max_attempts=3,
        )
    )
    before = _profile(graph, runtime_session_factory)
    original_get = SQLProfileRepository.get

    def slow(self, tenant_id, profile_id, *, lock=False):
        loaded = original_get(self, tenant_id, profile_id, lock=lock)
        if lock:
            self._session.execute(text("SELECT pg_sleep(3)"))
        return loaded

    monkeypatch.setattr(SQLProfileRepository, "get", slow)
    with pytest.raises(CommandTimeout) as raised:
        _update_profile(runtime_session_factory.begin, graph, before, "Too slow")
    assert raised.value.sqlstate == "57014"
    assert _gate_available(owner_engine)
    after = _profile(graph, runtime_session_factory)
    assert (after.title, after.concurrency_version) == (before.title, before.concurrency_version)


def test_service_write_rejects_an_already_used_transaction(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    before = _profile(graph, runtime_session_factory)
    with runtime_session_factory.begin() as session:
        session.execute(text("SELECT 1"))  # the transaction is no longer fresh
        with pytest.raises(UnsupportedTransactionContext, match="fresh transaction"):
            _update_profile(lambda: nullcontext(session), graph, before, "Used")
        assert not holds_installation_gate(session)
        assert _advisory_locks(session) == 0  # not gated late
    after = _profile(graph, runtime_session_factory)
    assert (after.title, after.concurrency_version) == (before.title, before.concurrency_version)


def test_service_write_rejects_pending_changes(
    graph: RuntimeGraph, runtime_session_factory: sessionmaker[Session]
) -> None:
    before = _profile(graph, runtime_session_factory)
    session = runtime_session_factory()
    try:
        now = datetime.now(UTC)
        session.add(TenantRecord(id=uuid4(), name="x", slug=f"x-{uuid4()}", created_at=now,
                                 updated_at=now))  # fmt: skip
        with pytest.raises(UnsupportedTransactionContext):
            _update_profile(lambda: nullcontext(session), graph, before, "Pending")
    finally:
        session.rollback()
        session.close()


def test_writes_joined_to_an_ungated_caller_transaction_are_rejected(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    runtime_engine: Engine,
) -> None:
    before = _profile(graph, runtime_session_factory)
    with runtime_engine.connect() as connection:
        transaction = connection.begin()
        try:
            joined = sessionmaker(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            )
            with pytest.raises(UnsupportedTransactionContext, match="caller transaction"):
                _update_profile(joined.begin, graph, before, "Joined")
            with pytest.raises(UnsupportedTransactionContext, match="caller transaction"):
                with CommandBoundary(joined, LIMITS).transaction():
                    pytest.fail("The boundary must not join an ungated caller transaction.")
            with pytest.raises(UnsupportedTransactionContext):
                GrcService(lambda: SQLAlchemyUnitOfWork(joined)).create_catalog(
                    graph.tenant_id, f"joined-{uuid4()}", CatalogOriginType.CUSTOM
                )
            locks = connection.execute(
                text(
                    "SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() "
                    "AND locktype = 'advisory'"
                )
            ).scalar_one()
            assert locks == 0
        finally:
            transaction.rollback()
    after = _profile(graph, runtime_session_factory)
    assert (after.title, after.concurrency_version) == (before.title, before.concurrency_version)


def test_gate_mark_does_not_survive_pooled_connection_reuse(
    database_role_urls: dict[str, str],
) -> None:
    engine = create_role_engine(
        database_role_urls[RUNTIME_ROLE], RUNTIME_ROLE, poolclass=QueuePool, pool_size=1,
        max_overflow=0,
    )  # fmt: skip
    try:
        with _boundary(sessionmaker(bind=engine, expire_on_commit=False)).transaction() as session:
            assert connection_holds_installation_gate(session.connection())
        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                assert not connection_holds_installation_gate(connection)
                joined = sessionmaker(bind=connection, join_transaction_mode="create_savepoint")
                with pytest.raises(UnsupportedTransactionContext):
                    with CommandBoundary(joined, LIMITS).transaction():
                        pass
            finally:
                transaction.rollback()
    finally:
        engine.dispose()


def test_nested_services_inherit_the_command_without_commit_connection_or_second_gate(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    runtime_engine: Engine,
) -> None:
    before = _profile(graph, runtime_session_factory)
    catalog, revision, control = graph.ids["source"]
    title = f"nested-{uuid4()}"
    statements: list[str] = []
    with _boundary(runtime_session_factory).transaction() as session:
        connection = session.connection()
        checked_out = runtime_engine.pool.checkedout()

        def capture(conn, cursor, statement, parameters, context, executemany) -> None:
            if conn is connection:
                statements.append(statement)

        event.listen(runtime_engine, "before_cursor_execute", capture)
        try:
            nested = sessionmaker(
                bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
            )
            _update_profile(lambda: _joined(session), graph, before, title)
            ProfileService(nested.begin).create(graph.tenant_id, catalog, revision, title,
                                                [control])  # fmt: skip
            GrcService(lambda: SQLAlchemyUnitOfWork(nested)).create_catalog(
                graph.tenant_id, title, CatalogOriginType.CUSTOM
            )
        finally:
            event.remove(runtime_engine, "before_cursor_execute", capture)
        assert runtime_engine.pool.checkedout() == checked_out  # no new connection
        # Nothing was committed by the nested calls: an independent reader sees nothing yet.
        with owner_session_factory.begin() as owner:
            assert owner.scalar(select(func.count()).select_from(CatalogRecord)
                                .where(CatalogRecord.name == title)) == 0  # fmt: skip
            assert _profile(graph, owner_session_factory).title == before.title
    assert INSTALLATION_GATE_SQL not in statements
    assert not any("set_config" in statement for statement in statements)
    with owner_session_factory.begin() as owner:
        assert owner.scalar(select(func.count()).select_from(CatalogRecord)
                            .where(CatalogRecord.name == title)) == 1  # fmt: skip
    assert _profile(graph, runtime_session_factory).title == title


# --- REV-29.1b-02: CLI retries ------------------------------------------------------------


@pytest.fixture
def admin_cli(monkeypatch: pytest.MonkeyPatch, owner_session_factory: sessionmaker[Session]):
    """Operator CLI on the transitional owner credential with test bounds (no backoff)."""
    issuer = "https://issuer.example.test"
    monkeypatch.setattr(
        cli, "get_settings", lambda: Settings(_env_file=None, oidc_issuer_url=issuer)
    )
    monkeypatch.setattr(cli, "create_session_factory", lambda: owner_session_factory)
    monkeypatch.setattr(
        cli,
        "create_batch_command_boundary",
        lambda operation, session_factory=None: CommandBoundary(
            session_factory or owner_session_factory, LIMITS, operation=operation
        ),
    )
    tenant = GrcService(lambda: SQLAlchemyUnitOfWork(owner_session_factory)).create_tenant(
        "CLI retry", f"cli-retry-{uuid4().hex}"
    )
    return SimpleCli(issuer=issuer, tenant_id=tenant.id)


class SimpleCli:
    def __init__(self, *, issuer: str, tenant_id: UUID) -> None:
        self.issuer = issuer
        self.tenant_id = tenant_id


def _inject_rollbacks(monkeypatch: pytest.MonkeyPatch, cls: type, name: str, failures: int):
    """After the wrapped write ran, raise a server-side serialization failure ``failures``
    times; returns the attempt log (transaction id and gate state per attempt)."""
    original = getattr(cls, name)
    attempts: list[dict[str, Any]] = []

    def wrapper(self, *args, **kwargs):
        result = original(self, *args, **kwargs)
        session: Session = self._session
        attempts.append(
            {
                "xid": session.execute(text("SELECT txid_current()")).scalar_one(),
                "gated": holds_installation_gate(session),
                "args": (args, tuple(sorted(kwargs.items()))),
            }
        )
        if len(attempts) <= failures:
            session.execute(text(SERIALIZATION_FAILURE))
        return result

    monkeypatch.setattr(cls, name, wrapper)
    return attempts


def _admin_rows(owner: sessionmaker[Session], issuer: str, subject: str) -> tuple[int, int]:
    with owner.begin() as session:
        identities = session.scalar(
            select(func.count())
            .select_from(UserIdentityRecord)
            .where(UserIdentityRecord.issuer == issuer, UserIdentityRecord.subject == subject)
        )
        memberships = session.scalar(
            select(func.count())
            .select_from(TenantMembershipRecord)
            .join(UserIdentityRecord, UserIdentityRecord.id == TenantMembershipRecord.user_id)
            .where(UserIdentityRecord.issuer == issuer, UserIdentityRecord.subject == subject)
        )
    return identities, memberships


def test_cli_bootstrap_admin_retries_a_confirmed_rollback_once_per_attempt(
    admin_cli: SimpleCli,
    owner_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject = f"cli-retry-{uuid4()}"
    attempts = _inject_rollbacks(monkeypatch, SQLMembershipRepository, "assign", failures=1)
    identity_id, membership_id = cli._bootstrap_tenant_admin(
        issuer=admin_cli.issuer, subject=subject, tenant_id=admin_cli.tenant_id
    )
    assert len(attempts) == 2
    assert attempts[0]["xid"] != attempts[1]["xid"]  # fresh transaction per attempt
    assert all(attempt["gated"] for attempt in attempts)
    # Original inputs on every attempt; the identity row itself is re-created (new id) because
    # attempt 1 was rolled back completely.
    first, second = (dict(attempt["args"][1]) for attempt in attempts)
    assert {key: first[key] for key in ("tenant_id", "role", "status")} == {
        key: second[key] for key in ("tenant_id", "role", "status")
    }
    assert _admin_rows(owner_session_factory, admin_cli.issuer, subject) == (1, 1)
    with owner_session_factory.begin() as session:
        membership = session.get(TenantMembershipRecord, membership_id)
        assert membership is not None and membership.user_id == identity_id


def test_cli_retry_exhaustion_persists_nothing(
    admin_cli: SimpleCli,
    owner_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subject = f"cli-exhausted-{uuid4()}"
    attempts = _inject_rollbacks(monkeypatch, SQLMembershipRepository, "assign", failures=99)
    with pytest.raises(CommandRetryExhausted) as raised:
        cli._bootstrap_tenant_admin(
            issuer=admin_cli.issuer, subject=subject, tenant_id=admin_cli.tenant_id
        )
    assert len(attempts) == LIMITS.max_attempts == raised.value.attempts
    assert _admin_rows(owner_session_factory, admin_cli.issuer, subject) == (0, 0)


def test_cli_does_not_retry_validation_failures_or_uncertain_commits(
    admin_cli: SimpleCli,
    owner_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = {"count": 0}
    original_begin = owner_session_factory.__call__

    def counting_factory() -> Session:
        calls["count"] += 1
        return original_begin()

    monkeypatch.setattr(cli, "create_session_factory", lambda: counting_factory)
    with pytest.raises(ValueError, match="does not exist"):
        cli._bootstrap_tenant_admin(issuer=admin_cli.issuer, subject="x", tenant_id=uuid4())
    assert calls["count"] == 1

    subject = f"cli-uncertain-{uuid4()}"

    def lost_commit(self: Session) -> None:
        raise OperationalError(
            "COMMIT", {}, Exception("server closed the connection"), connection_invalidated=True
        )

    calls["count"] = 0
    monkeypatch.setattr(Session, "commit", lost_commit)
    with pytest.raises(CommandOutcomeUnknown):
        cli._bootstrap_tenant_admin(
            issuer=admin_cli.issuer, subject=subject, tenant_id=admin_cli.tenant_id
        )
    monkeypatch.undo()
    assert calls["count"] == 1
    assert _admin_rows(owner_session_factory, admin_cli.issuer, subject) == (0, 0)


def test_cli_catalog_import_reads_input_before_the_gate_and_retries_confirmed_rollbacks(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(database, "create_session_factory", lambda: runtime_session_factory)
    monkeypatch.setattr(
        database,
        "create_batch_command_boundary",
        lambda operation, session_factory=None: CommandBoundary(
            session_factory or runtime_session_factory, LIMITS, operation=operation
        ),
    )
    source = tmp_path / "catalog.json"
    source.write_bytes(SAMPLE_CATALOG.read_bytes())
    attempts = _inject_rollbacks(monkeypatch, SQLCatalogRevisionRepository, "add", failures=1)
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with hold_gate(owner_engine):
            future = executor.submit(
                cli._import_catalog,
                tenant_id=graph.tenant_id,
                path=source,
                metadata=CatalogImportMetadata(catalog_name=f"cli-{uuid4()}"),
                target_catalog_id=None,
            )
            _wait_for_gate_waiter(owner_engine, future)
            source.unlink()  # the bytes were read before the command waited for the gate
        result = future.result(timeout=WAIT_SECONDS)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    assert result.created
    assert len(attempts) == 2 and attempts[0]["xid"] != attempts[1]["xid"]
    with snapshot_read_transaction(runtime_session_factory) as session:
        revisions = session.scalar(
            select(func.count())
            .select_from(CatalogRevisionRecord)
            .where(
                CatalogRevisionRecord.tenant_id == graph.tenant_id,
                CatalogRevisionRecord.catalog_id == result.catalog.id,
            )
        )
    assert revisions == 1


# --- REV-29.1b-02: Compose seed -----------------------------------------------------------


def _load_compose_seed(name: str):
    spec = importlib.util.spec_from_file_location(
        name, ROOT / "infrastructure/docker/seed-demo-catalog.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def compose_seed(
    monkeypatch: pytest.MonkeyPatch,
    database_role_urls: dict[str, str],
    owner_session_factory: sessionmaker[Session],
):
    """The Compose seed module wired to a fresh demo-like tenant (transitional owner role)."""
    from app.persistence.database_roles import OWNER_ROLE

    module = _load_compose_seed(f"compose_seed_{uuid4().hex}")
    tenant = GrcService(lambda: SQLAlchemyUnitOfWork(owner_session_factory)).create_tenant(
        "Compose seed", f"compose-seed-{uuid4().hex}"
    )
    settings = Settings(
        _env_file=None,
        auth_mode="demo",
        demo_auth_secret=SECRET,
        database_url=database_role_urls[OWNER_ROLE],
        command_max_attempts=3,
    )
    monkeypatch.setattr(module, "get_settings", lambda: settings)
    monkeypatch.setattr(module, "DEMO_TENANT_ID", tenant.id)
    monkeypatch.setattr(module, "CATALOG_PATH", SAMPLE_CATALOG)
    monkeypatch.setattr(
        module, "CATALOG_UUID", UUID(json.loads(SAMPLE_CATALOG.read_bytes())["catalog"]["uuid"])
    )
    monkeypatch.setattr(module, "SEED_NAME", f"test-{uuid4()}")
    module.test_tenant_id = tenant.id
    with owner_session_factory.begin() as session:
        existed = session.execute(text("SELECT to_regclass('compose_demo_seeds')")).scalar_one()
    yield module
    if existed is None:
        # The transitional marker table is not part of the migrated schema (Package 2); a
        # committed seed run must not leave it behind for the role-classification checks.
        with owner_session_factory.begin() as session:
            session.execute(text("DROP TABLE IF EXISTS compose_demo_seeds"))


def _seed_state(owner: sessionmaker[Session], module) -> tuple[int, int]:
    with owner.begin() as session:
        catalogs = session.scalar(
            select(func.count()).select_from(CatalogRecord)
            .where(CatalogRecord.tenant_id == module.test_tenant_id)
        )  # fmt: skip
        markers = session.execute(
            text("SELECT count(*) FROM compose_demo_seeds WHERE name = :name"),
            {"name": module.SEED_NAME},
        ).scalar_one()
    return catalogs, markers


def _wrap_seed(monkeypatch: pytest.MonkeyPatch, module, failures: int) -> list[dict[str, Any]]:
    original = module.seed_catalog
    attempts: list[dict[str, Any]] = []

    def wrapper(connection, catalog_path, *, content=None):
        result = original(connection, catalog_path, content=content)
        attempts.append(
            {
                "xid": connection.execute(text("SELECT txid_current()")).scalar_one(),
                "gated": connection_holds_installation_gate(connection),
                "content": content,
            }
        )
        if len(attempts) <= failures:
            connection.execute(text(SERIALIZATION_FAILURE))
        return result

    monkeypatch.setattr(module, "seed_catalog", wrapper)
    return attempts


def test_compose_seed_rejects_an_ungated_connection(owner_engine: Engine, compose_seed) -> None:
    with owner_engine.connect() as connection:
        transaction = connection.begin()
        try:
            with pytest.raises(UnsupportedTransactionContext):
                compose_seed.seed_catalog(connection, SAMPLE_CATALOG)
            assert not connection.execute(
                text("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid() "
                     "AND locktype = 'advisory'")
            ).scalar_one()  # fmt: skip
        finally:
            transaction.rollback()


def test_compose_seed_main_waits_for_the_gate_and_retries_a_confirmed_rollback(
    compose_seed,
    owner_engine: Engine,
    owner_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    attempts = _wrap_seed(monkeypatch, compose_seed, failures=1)
    executor = ThreadPoolExecutor(max_workers=1)
    try:
        with hold_gate(owner_engine):
            future = executor.submit(compose_seed.main)
            _wait_for_gate_waiter(owner_engine, future)
            assert not future.done()
        future.result(timeout=WAIT_SECONDS * 3)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
    assert len(attempts) == 2
    assert attempts[0]["xid"] != attempts[1]["xid"]
    assert all(attempt["gated"] for attempt in attempts)
    assert attempts[0]["content"] is attempts[1]["content"]  # read once, before the gate
    assert "Demo NIST catalog imported." in capsys.readouterr().out
    assert _seed_state(owner_session_factory, compose_seed) == (1, 1)

    # Idempotency is preserved: a second run changes nothing.
    compose_seed.main()
    assert "already applied" in capsys.readouterr().out
    assert _seed_state(owner_session_factory, compose_seed) == (1, 1)


def test_compose_seed_retry_exhaustion_persists_nothing(
    compose_seed,
    owner_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = _wrap_seed(monkeypatch, compose_seed, failures=99)
    with pytest.raises(CommandRetryExhausted) as raised:
        compose_seed.main()
    assert len(attempts) == 3 == raised.value.attempts
    with owner_session_factory.begin() as session:
        table = session.execute(text("SELECT to_regclass('compose_demo_seeds')")).scalar_one()
    if table is not None:
        assert _seed_state(owner_session_factory, compose_seed) == (0, 0)
    else:  # the transitional marker table was never committed
        with owner_session_factory.begin() as session:
            assert session.scalar(
                select(func.count()).select_from(CatalogRecord)
                .where(CatalogRecord.tenant_id == compose_seed.test_tenant_id)
            ) == 0  # fmt: skip


def test_compose_seed_does_not_retry_an_uncertain_commit(
    compose_seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts = _wrap_seed(monkeypatch, compose_seed, failures=0)

    original_commit = Session.commit

    def lost_commit(self: Session) -> None:
        if isinstance(self.get_bind(), Connection):
            return original_commit(self)  # nested savepoint sessions release normally
        raise OperationalError(
            "COMMIT", {}, Exception("server closed the connection"), connection_invalidated=True
        )

    monkeypatch.setattr(Session, "commit", lost_commit)
    try:
        with pytest.raises(CommandOutcomeUnknown):
            compose_seed.main()
    finally:
        monkeypatch.setattr(Session, "commit", original_commit)
    assert len(attempts) == 1


def test_compose_seed_failure_does_not_reach_the_installation_gate_without_demo_mode(
    compose_seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        compose_seed, "get_settings", lambda: Settings(_env_file=None, auth_mode="keycloak")
    )
    started = threading.Event()
    monkeypatch.setattr(compose_seed, "create_engine", lambda *a, **k: started.set())
    with pytest.raises(RuntimeError, match="requires AUTH_MODE=demo"):
        compose_seed.main()
    assert not started.is_set()


# --- transaction_timeout (PostgreSQL 17) ---------------------------------------------------


def test_transaction_timeout_terminates_an_overlong_command_without_effects_or_retry(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    owner_session_factory: sessionmaker[Session],
    owner_engine: Engine,
    database_role_urls: dict[str, str],
) -> None:
    """Every statement stays below statement_timeout; the transaction as a whole exceeds
    transaction_timeout. PostgreSQL terminates the session (25P04), the command fails as a
    timeout after exactly one attempt, nothing persists and the pool hands out a usable
    connection afterwards."""
    engine = create_role_engine(
        database_role_urls[RUNTIME_ROLE], RUNTIME_ROLE, poolclass=QueuePool, pool_size=1,
        max_overflow=0,
    )  # fmt: skip
    try:
        with engine.connect() as probe:
            version = int(probe.execute(text("SHOW server_version_num")).scalar_one())
        if version < 170000:
            pytest.fail("transaction_timeout requires PostgreSQL 17; the test clusters run 17.x.")
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        limits = CommandLimits(
            gate_timeout_ms=500,
            lock_timeout_ms=500,
            statement_timeout_ms=1_500,
            transaction_timeout_ms=1_500,
            max_attempts=3,
            retry_backoff_ms=0,
        )
        before = _profile(graph, runtime_session_factory)
        attempts: list[int] = []

        def operation() -> None:
            with CommandBoundary(factory, limits, operation="test.tx_timeout").transaction() as (
                session
            ):
                attempts.append(session.execute(text("SELECT pg_backend_pid()")).scalar_one())
                _update_profile(lambda: _joined(session), graph, before, "Overlong")
                for _ in range(10):  # each statement < statement_timeout; total > 1.5 s
                    session.execute(text("SELECT pg_sleep(0.4)"))

        started = time.monotonic()
        with pytest.raises(CommandTimeout) as raised:
            run_command(operation, limits=limits, name="test.tx_timeout")
        elapsed = time.monotonic() - started
        assert raised.value.sqlstate == "25P04"  # idle/active transaction_timeout
        assert len(attempts) == 1  # a timeout is never retried
        assert 1.4 <= elapsed < 4.0
        terminated_pid = attempts[0]

        # No persisted effect and the gate is free.
        after = _profile(graph, owner_session_factory)
        assert (after.title, after.concurrency_version) == (
            before.title,
            before.concurrency_version,
        )
        assert _gate_available(owner_engine)
        with owner_session_factory.begin() as owner:
            assert not owner.execute(
                text("SELECT count(*) FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": terminated_pid},
            ).scalar_one()

        # The single pooled slot is usable again: a fresh command on a new backend succeeds.
        with CommandBoundary(factory, LIMITS, operation="test.after_timeout").transaction() as (
            session
        ):
            pid = session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            assert holds_installation_gate(session)
            updated = _update_profile(lambda: _joined(session), graph, before, "After timeout")
        assert pid != terminated_pid
        assert updated.concurrency_version == before.concurrency_version + 1
        assert _profile(graph, owner_session_factory).title == "After timeout"
    finally:
        engine.dispose()


# --- Retry contract for standalone and nested writers (ADR 0029 §10 D8.4) -----------------


def test_standalone_service_write_is_single_attempt_and_retryable_as_a_whole_command(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _profile(graph, runtime_session_factory)
    attempts = _inject_rollbacks(monkeypatch, SQLProfileRepository, "get", failures=2)
    service = ProfileService(runtime_session_factory.begin)

    # A direct call is one attempt: the known rollback is reported, never retried inside.
    with pytest.raises(RetryableCommandRollback) as raised:
        _update_profile(runtime_session_factory.begin, graph, before, "Direct")
    assert raised.value.sqlstate == "40001"
    assert len(attempts) == 1

    # Wrapped by the caller, the whole call is retried with the original token.
    updated = run_command(
        lambda: service.update(graph.tenant_id, before.id, before.concurrency_version,
                               "Wrapped", None, "d", list(before.imports)),
        limits=LIMITS,
        name="test.standalone_retry",
    )  # fmt: skip
    # Transactions: the failed direct call, one failed wrapped attempt, one successful attempt
    # (the service may read the profile more than once inside one transaction).
    assert len({attempt["xid"] for attempt in attempts}) == 3
    assert all(attempt["gated"] for attempt in attempts)
    assert updated.concurrency_version == before.concurrency_version + 1
    assert _profile(graph, runtime_session_factory).title == "Wrapped"


def test_raw_factory_unit_of_work_is_single_attempt_and_retryable_as_a_whole_command(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.application.catalog_import import CatalogImportService

    attempts = _inject_rollbacks(monkeypatch, SQLCatalogRevisionRepository, "add", failures=2)
    importer = CatalogImportService(lambda: SQLAlchemyUnitOfWork(runtime_session_factory))
    content = SAMPLE_CATALOG.read_bytes()
    name = f"uow-{uuid4()}"

    with pytest.raises(RetryableCommandRollback):
        importer.import_catalog(graph.tenant_id, content,
                                metadata=CatalogImportMetadata(catalog_name=name))  # fmt: skip
    assert len(attempts) == 1

    result = run_command(
        lambda: importer.import_catalog(
            graph.tenant_id, content, metadata=CatalogImportMetadata(catalog_name=name)
        ),
        limits=LIMITS,
        name="test.uow_retry",
    )
    assert len(attempts) == 3
    assert len({attempt["xid"] for attempt in attempts}) == 3
    assert all(attempt["gated"] for attempt in attempts)
    with snapshot_read_transaction(runtime_session_factory) as session:
        catalogs = session.scalar(
            select(func.count())
            .select_from(CatalogRecord)
            .where(CatalogRecord.tenant_id == graph.tenant_id, CatalogRecord.name == name)
        )
    assert result.created and catalogs == 1


def test_nested_writers_never_retry_and_the_outer_command_retries_once_as_a_whole(
    graph: RuntimeGraph,
    runtime_session_factory: sessionmaker[Session],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = _profile(graph, runtime_session_factory)
    attempts = _inject_rollbacks(monkeypatch, SQLProfileRepository, "get", failures=1)
    outer: list[int] = []

    def command():
        with _boundary(runtime_session_factory).transaction() as session:
            outer.append(session.execute(text("SELECT txid_current()")).scalar_one())
            return _update_profile(lambda: _joined(session), graph, before, "Outer retry")

    updated = run_command(command, limits=LIMITS, name="test.nested_no_retry")
    # One nested call per outer attempt: the nested service did not retry on its own.
    assert len(outer) == 2 and len(set(outer)) == 2
    assert {attempt["xid"] for attempt in attempts} == set(outer)
    assert updated.concurrency_version == before.concurrency_version + 1
