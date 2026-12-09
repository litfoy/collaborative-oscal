# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Transaction-local actor context (ADR 0029 §7, §10 D8.2/D8.3; milestone 29.1c1).

One shared helper sets exactly three PostgreSQL settings on the *business connection* of a
gated command transaction:

* ``collaborative_oscal.actor_id``  – stable internal actor UUID (``user_identities.id``);
* ``collaborative_oscal.tenant_id`` – tenant UUID of the command;
* ``collaborative_oscal.operation`` – explicit operation label.

Values are always bound parameters of ``set_config(name, value, true)`` (transaction-local,
never session defaults), so they disappear at COMMIT and ROLLBACK and never survive
connection-pool reuse. They are established only after the installation gate and before any
protected work, autoflush or savepoint creation.

**Trust boundary (ADR 0029 D6).** The context is an *assertion by the trusted writer*. It is
not proof of token validity, of a natural person, of identity assurance, of resource
authorization, of independence or of complete provenance coverage. Adapters authenticate;
services authorize; PostgreSQL enforces structure (and, after Package 2 activation, guard
and capture). In milestone 29.1c1 no trigger reads the context yet; the helper is the
foundation that compatible writers use. Missing context is never filled with a fallback
actor.

**Nesting.** :func:`nested_operation` runs a nested unit inside a SAVEPOINT on the same
connection and outer transaction. It inherits actor and tenant (substitution is rejected),
never takes or releases the gate and never commits. PostgreSQL semantics used:

* ``SAVEPOINT`` keeps the current values;
* a ``set_config(..., true)`` *inside* the savepoint is undone by ``ROLLBACK TO SAVEPOINT``
  and kept by ``RELEASE SAVEPOINT`` (so the outer label is restored explicitly on release
  and verified after rollback);
* outer ``COMMIT``/``ROLLBACK`` and connection invalidation discard everything; a later
  transaction reads ``''`` (placeholder already defined) or ``NULL`` (never defined), both
  treated as *missing*.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import Connection, text
from sqlalchemy.orm import Session

from app.persistence.command_boundary import (
    UnsupportedTransactionContext,
    connection_holds_installation_gate,
)

ACTOR_ID_SETTING = "collaborative_oscal.actor_id"
TENANT_ID_SETTING = "collaborative_oscal.tenant_id"
OPERATION_SETTING = "collaborative_oscal.operation"
CONTEXT_SETTINGS = (ACTOR_ID_SETTING, TENANT_ID_SETTING, OPERATION_SETTING)

#: Operation labels are explicit, lowercase dotted identifiers (for example
#: ``implementations.update``). They are descriptive only: never an authorization decision
#: or an SoD classification.
OPERATION_LABEL_PATTERN = re.compile(r"[a-z][a-z0-9_]*(?:[.:][a-z][a-z0-9_]*)*")
OPERATION_LABEL_MAX_LENGTH = 128
_NIL_UUID = UUID(int=0)
_CANONICAL_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MARK = "collaborative_oscal.actor_context"

_SET_CONTEXT = text(
    "SELECT set_config(:actor_setting, :actor_id, true), "
    "set_config(:tenant_setting, :tenant_id, true), "
    "set_config(:operation_setting, :operation, true)"
)
_SET_OPERATION = text("SELECT set_config(:operation_setting, :operation, true)")
_READ_CONTEXT = text(
    "SELECT current_setting(:actor_setting, true), current_setting(:tenant_setting, true), "
    "current_setting(:operation_setting, true)"
)
_SETTING_PARAMETERS = {
    "actor_setting": ACTOR_ID_SETTING,
    "tenant_setting": TENANT_ID_SETTING,
    "operation_setting": OPERATION_SETTING,
}


class ActorContextError(RuntimeError):
    """The actor context contract was violated (programming error; never retried)."""


class MissingActorContext(ActorContextError):
    pass


class MalformedActorContext(ActorContextError):
    pass


class ActorContextSubstitution(ActorContextError):
    """A nested or joined operation attempted to change the outer actor or tenant."""


def validate_operation_label(operation: object) -> str:
    if (
        not isinstance(operation, str)
        or len(operation) > OPERATION_LABEL_MAX_LENGTH
        or OPERATION_LABEL_PATTERN.fullmatch(operation) is None
    ):
        raise MalformedActorContext("The operation label is missing or malformed.")
    return operation


def _validate_uuid(value: object, name: str) -> UUID:
    if not isinstance(value, UUID) or value == _NIL_UUID:
        raise MalformedActorContext(f"The {name} must be a non-nil UUID.")
    return value


@dataclass(frozen=True, slots=True)
class ActorContext:
    """Typed transaction-local context: stable actor ID, tenant ID and operation label.

    The actor ID must come from a trusted authentication adapter (the resolved identity's
    internal ID) or, from Package 2, a fixed technical actor — never from an HTTP header,
    an arbitrary CLI argument or an OSCAL party.
    """

    actor_id: UUID
    tenant_id: UUID
    operation: str

    def __post_init__(self) -> None:
        _validate_uuid(self.actor_id, "actor ID")
        _validate_uuid(self.tenant_id, "tenant ID")
        validate_operation_label(self.operation)

    def with_operation(self, operation: str) -> ActorContext:
        return ActorContext(self.actor_id, self.tenant_id, operation)


@dataclass(slots=True)
class _ContextMark:
    transaction: object
    base: ActorContext
    labels: list[str] = field(default_factory=list)

    @property
    def current(self) -> ActorContext:
        return self.base.with_operation(self.labels[-1])


def _current_mark(connection: Connection) -> _ContextMark | None:
    mark = connection.info.get(_MARK)
    transaction = connection.get_transaction()
    if mark is None or transaction is None or mark.transaction is not transaction:
        return None
    return mark


def _parse_uuid(value: str, name: str) -> UUID:
    if _CANONICAL_UUID.fullmatch(value) is None:
        raise MalformedActorContext(f"The transaction {name} setting is malformed.")
    return _validate_uuid(UUID(value), name)


def read_actor_context(connection: Connection) -> ActorContext | None:
    """Read the actual PostgreSQL settings of the connection's current transaction.

    Returns ``None`` when no context is set (``NULL`` and ``''`` are both *missing*), and
    raises :class:`MalformedActorContext` for partial or malformed values.
    """
    row = connection.execute(_READ_CONTEXT, _SETTING_PARAMETERS).one()
    values = [value or "" for value in row]
    if not any(values):
        return None
    if not all(values):
        raise MalformedActorContext("The transaction actor context is incomplete.")
    actor_id, tenant_id, operation = values
    return ActorContext(
        _parse_uuid(actor_id, "actor ID"),
        _parse_uuid(tenant_id, "tenant ID"),
        validate_operation_label(operation),
    )


def require_actor_context(connection: Connection) -> ActorContext:
    """Return the verified context of the current gated transaction or raise.

    Verifies the actual PostgreSQL settings, not only the Python marker, and rejects any
    divergence between them.
    """
    actual = read_actor_context(connection)
    mark = _current_mark(connection)
    if actual is None or mark is None:
        raise MissingActorContext("This transaction has no established actor context.")
    if actual != mark.current:
        raise ActorContextSubstitution(
            "The transaction actor context differs from the established context."
        )
    return actual


def _require_gated(connection: Connection) -> None:
    if not connection_holds_installation_gate(connection):
        raise UnsupportedTransactionContext(
            "Actor context can only be established in a command transaction that holds the "
            "installation gate."
        )


def establish_actor_context(connection: Connection, context: ActorContext) -> None:
    """Set the context once per gated transaction, immediately after the gate.

    Rejects ungated transactions, a second establishment in the same transaction and a
    transaction whose settings were already changed by other code.
    """
    if not isinstance(context, ActorContext):
        raise MalformedActorContext("An ActorContext is required.")
    _require_gated(connection)
    if _current_mark(connection) is not None:
        raise ActorContextSubstitution("The actor context of this transaction is already set.")
    try:
        foreign = read_actor_context(connection) is not None
    except MalformedActorContext:
        foreign = True  # partial or malformed pre-existing values are foreign as well
    if foreign:
        raise ActorContextSubstitution("This transaction already carries foreign actor settings.")
    connection.execute(
        _SET_CONTEXT,
        {
            **_SETTING_PARAMETERS,
            "actor_id": str(context.actor_id),
            "tenant_id": str(context.tenant_id),
            "operation": context.operation,
        },
    )
    connection.info[_MARK] = _ContextMark(
        connection.get_transaction(), context, [context.operation]
    )


def inherit_actor_context(connection: Connection, expected: ActorContext) -> ActorContext:
    """Join an outer gated transaction whose context must match actor and tenant.

    Used when a command boundary is joined to a caller's gated connection: the joined scope
    never establishes or substitutes the outer context.
    """
    _require_gated(connection)
    current = require_actor_context(connection)
    if (current.actor_id, current.tenant_id) != (expected.actor_id, expected.tenant_id):
        raise ActorContextSubstitution("A joined command cannot change the actor or tenant.")
    return current


def _set_operation(connection: Connection, operation: str) -> None:
    connection.execute(_SET_OPERATION, {**_SETTING_PARAMETERS, "operation": operation})


@contextmanager
def nested_operation(
    session: Session,
    operation: str,
    *,
    actor_id: UUID | None = None,
    tenant_id: UUID | None = None,
) -> Iterator[Session]:
    """Run a nested operation in a SAVEPOINT of the current gated, context-bearing command.

    The nested scope inherits actor and tenant (``actor_id``/``tenant_id``, when given, must
    equal the outer values), uses the same connection and outer transaction, never takes or
    releases the gate and never commits. Pending outer changes are flushed under the outer
    label before ``SAVEPOINT``; the nested label is set inside the savepoint. On success the
    savepoint is released and the outer label explicitly restored; on failure the savepoint
    is rolled back, which restores the outer settings, and this is verified.
    """
    label = validate_operation_label(operation)
    connection = session.connection()
    _require_gated(connection)
    outer = require_actor_context(connection)
    if actor_id is not None and _validate_uuid(actor_id, "actor ID") != outer.actor_id:
        raise ActorContextSubstitution("A nested operation cannot substitute the actor.")
    if tenant_id is not None and _validate_uuid(tenant_id, "tenant ID") != outer.tenant_id:
        raise ActorContextSubstitution("A nested operation cannot substitute the tenant.")
    mark = _current_mark(connection)
    assert mark is not None  # guaranteed by require_actor_context
    session.flush()  # outer pending work is attributed to the outer operation
    mark.labels.append(label)
    try:
        with session.begin_nested():
            # SQLAlchemy emits SAVEPOINT lazily, when the nested transaction first acquires
            # its connection; acquire it explicitly so the label is set *inside* the
            # savepoint (nothing is pending, so this triggers no autoflush).
            if session.connection() is not connection:
                raise UnsupportedTransactionContext(
                    "A nested operation must use the outer command connection."
                )
            _set_operation(connection, label)
            yield session
            # leaving the block flushes nested work under the nested label, then RELEASE
    except BaseException:
        mark.labels.pop()
        _verify_restored_after_rollback(session, connection, outer)
        raise
    mark.labels.pop()
    _set_operation(connection, outer.operation)  # RELEASE keeps the nested label
    if require_actor_context(connection) != outer:
        raise ActorContextSubstitution("The outer operation label was not restored.")


def _verify_restored_after_rollback(
    session: Session, connection: Connection, outer: ActorContext
) -> None:
    """After ROLLBACK TO SAVEPOINT the outer settings must be back in force.

    Skipped when the connection or outer transaction is no longer usable: the owning
    command boundary then rolls back (or discards) the whole transaction, which removes
    every transaction-local setting.
    """
    if connection.invalidated or connection.closed or not session.in_transaction():
        return
    try:
        restored = read_actor_context(connection)
    except Exception:  # noqa: BLE001 - outer transaction aborted; the owner rolls back
        return
    if restored != outer:
        raise ActorContextSubstitution(
            "The outer actor context was not restored after savepoint rollback."
        )
