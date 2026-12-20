# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Installation-wide write gate and command transaction boundary (ADR 0029 §10, D7/D8).

Milestone 29.1b. This module is deliberately small and explicit; it is not a general
transaction framework.

* **Installation gate.** Every supported writer takes the transaction-level advisory lock
  ``pg_advisory_xact_lock(8188815197680786)`` on its business connection before any
  decision-relevant read, row lock, DML or flush. The lock is held until the outer
  transaction commits or rolls back. It is cooperative: arbitrary SQL does not honour it,
  and it does not replace constraints, ACLs, triggers or ADR 0022 token checks.
* **Command boundary** (:class:`CommandBoundary`). Opens a fresh Session and an explicit
  READ COMMITTED transaction, sets transaction-local timeouts, acquires the gate as a
  separate statement with autoflush suppressed, re-evaluates the caller-supplied
  authorization inside the transaction, runs the business operation, and owns the final
  flush/commit or rollback and the Session close.
* **Retry** (:func:`run_command`). Re-runs a whole command, with a fresh Session, gate and
  authorization, only after a *known* rollback caused by a deadlock or serialization
  failure. Stale-token, authorization, validation and uncertain-commit outcomes are never
  retried.
* **Snapshot reads** (:func:`snapshot_read_transaction`). Pure reads run in a
  REPEATABLE READ, READ ONLY transaction: they never take the gate or row locks
  (PostgreSQL rejects ``FOR UPDATE``/``FOR SHARE`` in read-only transactions) and see one
  consistent snapshot across their queries.

Application services participate through :func:`gated_session` /
:func:`ensure_installation_gate`, which accept exactly three transaction contexts:

1. **Nested, boundary Session.** The Session's transaction was gated by a
   :class:`CommandBoundary`: the service inherits it (no new connection, no commit, no
   second gate statement).
2. **Nested, joined Session.** The Session is bound to a caller-owned Connection whose
   current transaction already holds the gate (seed savepoint scopes inside a gated
   command): the service inherits it the same way.
3. **Standalone.** A fresh Engine-bound Session whose transaction has not acquired a
   connection yet: the call is run as a command on that transaction (READ COMMITTED,
   interactive bounds, gate as the first statement, flush before the scope commits,
   command error translation). The session scope remains the single transaction owner.

Every other context (a transaction that already executed SQL or holds pending changes, or a
caller Connection without the gate) is rejected with :class:`UnsupportedTransactionContext`;
it is never silently repaired. A savepoint rollback cannot release a gate that the outer
transaction already holds.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import Connection, event, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, SessionTransaction

if TYPE_CHECKING:
    from app.config import Settings
    from app.persistence.actor_context import ActorContext

logger = logging.getLogger("app.command_boundary")


#: The single installation-wide write gate key reserved by ADR 0029 §10.
INSTALLATION_GATE_KEY = 8188815197680786
#: Exact gate statement (literal key, so it is identifiable in pg_stat_activity and logs).
INSTALLATION_GATE_SQL = f"SELECT pg_advisory_xact_lock({INSTALLATION_GATE_KEY})"
_GATE_STATEMENT = text(INSTALLATION_GATE_SQL)

#: SQLSTATEs after which PostgreSQL has rolled the transaction back and a whole-command
#: retry is eligible: deadlock_detected, serialization_failure.
RETRYABLE_SQLSTATES = frozenset({"40P01", "40001"})
#: lock_not_available (lock_timeout), query_canceled (statement_timeout),
#: transaction_timeout (PostgreSQL 17).
TIMEOUT_SQLSTATES = frozenset({"55P03", "57014", "25P04"})

_GATE_MARK = "collaborative_oscal.installation_gate"
_CONNECTED_MARK = "collaborative_oscal.transaction_connected"
_COMMAND_ISOLATION = {"isolation_level": "READ COMMITTED"}
_SNAPSHOT_READ = {"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
_TRANSACTION_TIMEOUT_MIN_SERVER = (17,)
_GATE_WAIT_REPORT_MS = 100.0


# --- Errors -------------------------------------------------------------------------------


class CommandError(Exception):
    """Base class for command-boundary outcomes (never subclasses ValueError/RuntimeError)."""

    code = "command_error"


class InstallationGateTimeout(CommandError):
    code = "installation_gate_timeout"

    def __init__(self, operation: str, waited_ms: float) -> None:
        self.operation = operation
        self.waited_ms = waited_ms
        super().__init__("The installation write gate was not acquired within its bound.")


class CommandTimeout(CommandError):
    code = "command_timeout"

    def __init__(self, operation: str, sqlstate: str | None) -> None:
        self.operation = operation
        self.sqlstate = sqlstate
        super().__init__("The command exceeded its lock, statement or transaction bound.")


class RetryableCommandRollback(CommandError):
    """PostgreSQL reported a deadlock/serialization failure; the transaction rolled back."""

    code = "command_transient_failure"

    def __init__(self, operation: str, sqlstate: str) -> None:
        self.operation = operation
        self.sqlstate = sqlstate
        super().__init__("The command was rolled back after a transient database conflict.")


class CommandRetryExhausted(CommandError):
    code = "command_retry_exhausted"

    def __init__(self, operation: str, attempts: int, sqlstate: str | None) -> None:
        self.operation = operation
        self.attempts = attempts
        self.sqlstate = sqlstate
        super().__init__("The command was rolled back on every bounded attempt.")


class CommandOutcomeUnknown(CommandError):
    """COMMIT was sent but its outcome is not known; never reported or retried as success."""

    code = "command_outcome_unknown"

    def __init__(self, operation: str) -> None:
        self.operation = operation
        super().__init__("The command outcome is unknown; reload current state before retrying.")


class CommandAuthorizationDenied(CommandError):
    """The authorization re-evaluated inside the command transaction denied the command."""

    code = "command_authorization_denied"

    def __init__(self) -> None:
        super().__init__("Tenant access denied.")


class UnsupportedTransactionContext(RuntimeError):
    """A write was attempted in a transaction context the command contract does not support.

    Raised instead of silently repairing an already-used, ungated or caller-configured
    transaction. This is a programming error, not a business outcome, and is never retried.
    """


# --- Limits -------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CommandLimits:
    """Finite bounds for one command (milliseconds)."""

    gate_timeout_ms: int
    lock_timeout_ms: int
    statement_timeout_ms: int
    transaction_timeout_ms: int
    max_attempts: int
    retry_backoff_ms: int = 50

    def __post_init__(self) -> None:
        values = (
            self.gate_timeout_ms,
            self.lock_timeout_ms,
            self.statement_timeout_ms,
            self.transaction_timeout_ms,
            self.max_attempts,
        )
        if any(value <= 0 for value in values) or self.retry_backoff_ms < 0:
            raise ValueError("Command limits must be finite and positive.")
        if not (
            self.gate_timeout_ms < self.statement_timeout_ms <= self.transaction_timeout_ms
            and self.lock_timeout_ms < self.statement_timeout_ms
        ):
            raise ValueError("Command limits must satisfy gate/lock < statement <= transaction.")

    @classmethod
    def interactive(cls, settings: Settings) -> CommandLimits:
        return cls(
            gate_timeout_ms=settings.command_gate_timeout_ms,
            lock_timeout_ms=settings.command_lock_timeout_ms,
            statement_timeout_ms=settings.command_statement_timeout_ms,
            transaction_timeout_ms=settings.command_transaction_timeout_ms,
            max_attempts=settings.command_max_attempts,
        )

    @classmethod
    def batch(cls, settings: Settings) -> CommandLimits:
        return cls(
            gate_timeout_ms=settings.batch_command_gate_timeout_ms,
            lock_timeout_ms=settings.command_lock_timeout_ms,
            statement_timeout_ms=settings.batch_command_statement_timeout_ms,
            transaction_timeout_ms=settings.batch_command_transaction_timeout_ms,
            max_attempts=settings.command_max_attempts,
        )


# --- Gate ---------------------------------------------------------------------------------


def sqlstate_of(error: BaseException) -> str | None:
    original = getattr(error, "orig", None)
    sqlstate = getattr(original, "sqlstate", None)
    return sqlstate if isinstance(sqlstate, str) else None


def configure_command_transaction(connection: Connection, limits: CommandLimits) -> None:
    """Set transaction-local bounds. Reads no table, takes no lock; precedes the gate."""
    assignments = [
        "set_config('lock_timeout', :lock_timeout, true)",
        "set_config('statement_timeout', :statement_timeout, true)",
    ]
    parameters = {
        "lock_timeout": f"{limits.gate_timeout_ms}ms",
        "statement_timeout": f"{limits.statement_timeout_ms}ms",
    }
    server_version = connection.dialect.server_version_info or ()
    if tuple(server_version[:1]) >= _TRANSACTION_TIMEOUT_MIN_SERVER:
        assignments.append("set_config('transaction_timeout', :transaction_timeout, true)")
        parameters["transaction_timeout"] = f"{limits.transaction_timeout_ms}ms"
    connection.execute(text("SELECT " + ", ".join(assignments)), parameters)


def acquire_installation_gate(
    connection: Connection, limits: CommandLimits | None = None, *, operation: str = "command"
) -> float:
    """Take the installation gate on ``connection``; return the wait in milliseconds.

    With ``limits`` the wait is bounded by the gate timeout (``lock_timeout`` configured by
    :func:`configure_command_transaction`), after which ``lock_timeout`` is narrowed to the
    business row-lock bound for the rest of the transaction.
    """
    started = time.monotonic()
    try:
        connection.execute(_GATE_STATEMENT)
    except DBAPIError as error:
        waited = (time.monotonic() - started) * 1000
        if sqlstate_of(error) in {"55P03", "57014"}:
            logger.warning(
                "installation_gate_timeout operation=%s waited_ms=%.0f", operation, waited
            )
            raise InstallationGateTimeout(operation, waited) from error
        raise
    waited = (time.monotonic() - started) * 1000
    _mark_connection_gated(connection)
    if limits is not None:
        connection.execute(
            text("SELECT set_config('lock_timeout', :lock_timeout, true)"),
            {"lock_timeout": f"{limits.lock_timeout_ms}ms"},
        )
    level = logging.INFO if waited >= _GATE_WAIT_REPORT_MS else logging.DEBUG
    logger.log(level, "installation_gate_acquired operation=%s waited_ms=%.0f", operation, waited)
    return waited


def _mark_connection_gated(connection: Connection) -> None:
    # Keyed to the root Transaction object: a pooled connection reused by a later
    # transaction never inherits the mark.
    connection.info[_GATE_MARK] = connection.get_transaction()


def connection_holds_installation_gate(connection: Connection) -> bool:
    """True if the gate was taken by this module in the Connection's current transaction."""
    transaction = connection.get_transaction()
    return transaction is not None and connection.info.get(_GATE_MARK) is transaction


def _mark_gated(session: Session) -> None:
    session.info[_GATE_MARK] = session.get_transaction()


def _clear_marks(session: Session) -> None:
    session.info.pop(_GATE_MARK, None)
    session.info.pop(_CONNECTED_MARK, None)


@event.listens_for(Session, "after_begin")
def _record_transaction_connected(
    session: Session, transaction: SessionTransaction, connection: Connection
) -> None:
    """Remember that the Session's current transaction has acquired a connection."""
    session.info[_CONNECTED_MARK] = session.get_transaction()


def _transaction_connected(session: Session) -> bool:
    transaction = session.get_transaction()
    return transaction is not None and session.info.get(_CONNECTED_MARK) is transaction


def _joins_external_transaction(session: Session) -> bool:
    """True if the Session is bound to a caller-owned Connection rather than an Engine."""
    return isinstance(session.get_bind(), Connection)


def holds_installation_gate(session: Session) -> bool:
    """True if this Session's current transaction was gated by this module."""
    transaction = session.get_transaction()
    return transaction is not None and session.info.get(_GATE_MARK) is transaction


def _standalone_limits() -> CommandLimits:
    from app.config import get_settings

    return CommandLimits.interactive(get_settings())


def ensure_installation_gate(session: Session, *, operation: str = "service.command") -> bool:
    """Bring an application write into the command contract before any business SQL.

    Returns ``True`` if this call started a *standalone* command on a fresh transaction
    (the caller's session scope then owns commit/rollback of that command) and ``False``
    if the write inherits an outer gated transaction. Raises
    :class:`UnsupportedTransactionContext` for every other context; see the module docs.
    """
    if holds_installation_gate(session):
        return False
    bind = session.get_bind()
    if isinstance(bind, Connection):
        if connection_holds_installation_gate(bind):
            _mark_gated(session)
            return False
        raise UnsupportedTransactionContext(
            "A write joined to a caller transaction requires that transaction to hold the "
            "installation gate; open it through the command boundary."
        )
    if session.new or session.dirty or session.deleted or _transaction_connected(session):
        raise UnsupportedTransactionContext(
            "A standalone write must start on a fresh transaction; this transaction has "
            "already executed SQL or holds pending changes."
        )
    limits = _standalone_limits()
    try:
        connection = session.connection(execution_options=_COMMAND_ISOLATION)
        with session.no_autoflush:
            configure_command_transaction(connection, limits)
            acquire_installation_gate(connection, limits, operation=operation)
    except BaseException as error:
        # TB-ADR29-08: this call owns the standalone command from here on, but its caller
        # only learns that once we return. Translate setup failures (bounds, gate) like any
        # later failure of the command; the caller's scope rolls back, releasing the gate.
        translated = _translate(error, operation, committing=False)
        if translated is None:
            raise
        raise translated from error
    _mark_gated(session)
    return True


@contextmanager
def gated_session(
    session_scope: Callable[[], AbstractContextManager[Session]],
    *,
    operation: str = "service.command",
) -> Iterator[Session]:
    """Open an application write scope under the command contract.

    Nested in a gated transaction this adds nothing. For a standalone call it runs the
    scope's fresh transaction as a command: bounded gate first, flush inside the scope, and
    command error translation for timeouts, transient rollbacks and uncertain commits. It
    never retries; callers that want bounded retries wrap the call in :func:`run_command`.
    """
    standalone = False
    committing = False
    try:
        with session_scope() as session:
            standalone = ensure_installation_gate(session, operation=operation)
            yield session
            if standalone:
                session.flush()
                committing = True
    except BaseException as error:
        if not standalone:
            raise
        translated = _translate(error, operation, committing=committing)
        if translated is None:
            raise
        raise translated from error


# --- Boundary -----------------------------------------------------------------------------

CommandAuthorizer = Callable[[Session], None]


def _translate(error: BaseException, operation: str, *, committing: bool) -> BaseException | None:
    if isinstance(error, CommandError) or not isinstance(error, DBAPIError):
        return None
    sqlstate = sqlstate_of(error)
    if sqlstate in RETRYABLE_SQLSTATES:
        # Before COMMIT and at COMMIT alike, PostgreSQL reported the rollback.
        return RetryableCommandRollback(operation, sqlstate)
    if committing:
        if sqlstate is not None and sqlstate.startswith("23") and not error.connection_invalidated:
            return None  # deferred integrity failure reported by the server: rolled back
        logger.error("command_outcome_unknown operation=%s sqlstate=%s", operation, sqlstate)
        return CommandOutcomeUnknown(operation)
    if sqlstate in TIMEOUT_SQLSTATES:
        logger.warning("command_timeout operation=%s sqlstate=%s", operation, sqlstate)
        return CommandTimeout(operation, sqlstate)
    return None


def translate_command_error(
    error: BaseException, operation: str, *, committing: bool
) -> BaseException | None:
    """Map a database error of a command-owning transaction to its command outcome.

    For the transaction *owner* only (boundary, standalone service or unit of work); nested
    participants re-raise unchanged and the owner translates once.
    """
    return _translate(error, operation, committing=committing)


def _rollback_quietly(session: Session) -> None:
    try:
        session.rollback()
    except Exception:  # noqa: BLE001 - the connection may already be unusable; close() follows
        logger.warning("command_rollback_failed", exc_info=False)


class CommandBoundary:
    """Owns one command transaction at a time; see the module documentation.

    ``authorize`` re-evaluates the caller's existing authorization policy inside the gated
    transaction (for REST commands: active membership and tenant permission). Direct
    trusted callers (operator CLI, seeds) pass ``None``.

    ``actor_context`` (milestone 29.1c1, optional foundation path): when given, the
    transaction-local actor/tenant/operation context (``app.persistence.actor_context``)
    is set on the business connection immediately after the gate and before
    ``authorize`` or any business statement, flush or savepoint; every whole-command retry
    opens a new transaction and sets it afresh. A boundary joined to a caller's gated
    transaction never establishes or substitutes context; it requires the caller's context
    to carry the same actor and tenant. Without ``actor_context`` no context is set and none
    is invented. Production writers are wired to this path in ADR 0029 Package 2; the
    context is a trusted-writer assertion, not proof of authentication or assurance.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        limits: CommandLimits,
        *,
        operation: str = "command",
        authorize: CommandAuthorizer | None = None,
        actor_context: ActorContext | None = None,
    ) -> None:
        if actor_context is not None:
            from app.persistence.actor_context import ActorContext as _ActorContext
            from app.persistence.actor_context import MalformedActorContext

            if not isinstance(actor_context, _ActorContext):
                raise MalformedActorContext("An ActorContext is required.")
        self._session_factory = session_factory
        self.limits = limits
        self.operation = operation
        self._authorize = authorize
        self.actor_context = actor_context

    @contextmanager
    def transaction(self) -> Iterator[Session]:
        session = self._session_factory()
        committing = False
        try:
            if (
                session.in_transaction()
                or session.new
                or session.dirty
                or session.deleted
                or len(session.identity_map)
            ):
                raise RuntimeError("A command must start with a fresh Session.")
            joined = _joins_external_transaction(session)
            if joined:
                # A Session bound to a caller's Connection joins that caller's transaction
                # (seed savepoint scopes, test harnesses). It is supported only if the
                # caller already opened that transaction as a gated command; the boundary
                # never repairs an ungated or caller-configured transaction.
                bind = session.get_bind()
                assert isinstance(bind, Connection)
                if not connection_holds_installation_gate(bind):
                    raise UnsupportedTransactionContext(
                        "A command joined to a caller transaction requires that transaction "
                        "to hold the installation gate."
                    )
                session.connection()
            else:
                connection = session.connection(execution_options=_COMMAND_ISOLATION)
                with session.no_autoflush:
                    configure_command_transaction(connection, self.limits)
                    acquire_installation_gate(connection, self.limits, operation=self.operation)
            with session.no_autoflush:
                _mark_gated(session)
                if self.actor_context is not None:
                    self._apply_actor_context(session.connection(), joined=joined)
                if self._authorize is not None:
                    self._authorize(session)
            yield session
            session.flush()
            committing = True
            session.commit()
        except BaseException as error:
            _rollback_quietly(session)
            translated = _translate(error, self.operation, committing=committing)
            if translated is None:
                raise
            raise translated from error
        finally:
            _clear_marks(session)
            session.close()

    def _apply_actor_context(self, connection: Connection, *, joined: bool) -> None:
        from app.persistence.actor_context import (
            establish_actor_context,
            inherit_actor_context,
        )

        assert self.actor_context is not None
        if joined:
            inherit_actor_context(connection, self.actor_context)
        else:
            establish_actor_context(connection, self.actor_context)

    def __call__(self) -> Any:
        """Allow a boundary to be passed wherever a ``SessionScope`` factory is expected."""
        return self.transaction()


def run_command[T](
    operation: Callable[[], T],
    *,
    limits: CommandLimits,
    name: str = "command",
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run a whole command, retrying only known rollbacks from deadlock/serialization.

    ``operation`` must open its own command transaction(s) on every call, so each attempt
    uses a fresh Session, re-acquires the gate, re-evaluates authorization and business
    checks and reuses the caller's original expected concurrency tokens.
    """
    for attempt in range(1, limits.max_attempts + 1):
        try:
            result = operation()
        except RetryableCommandRollback as error:
            logger.warning(
                "command_rolled_back operation=%s attempt=%d max_attempts=%d sqlstate=%s",
                name,
                attempt,
                limits.max_attempts,
                error.sqlstate,
            )
            if attempt >= limits.max_attempts:
                logger.error(
                    "command_retry_exhausted operation=%s attempts=%d sqlstate=%s",
                    name,
                    attempt,
                    error.sqlstate,
                )
                raise CommandRetryExhausted(name, attempt, error.sqlstate) from error
            backoff = limits.retry_backoff_ms * attempt * (1 + random.random())  # noqa: S311
            sleep(backoff / 1000)
            continue
        if attempt > 1:
            logger.info("command_retry_succeeded operation=%s attempts=%d", name, attempt)
        return result
    raise AssertionError("unreachable")  # pragma: no cover


# --- Reads --------------------------------------------------------------------------------


@contextmanager
def snapshot_read_transaction(session_factory: Callable[[], Session]) -> Iterator[Session]:
    """A pure, ungated read in one REPEATABLE READ, READ ONLY snapshot."""
    session = session_factory()
    try:
        if not _joins_external_transaction(session):
            session.connection(execution_options=_SNAPSHOT_READ)
        yield session
        session.commit()
    except BaseException:
        _rollback_quietly(session)
        raise
    finally:
        session.close()
