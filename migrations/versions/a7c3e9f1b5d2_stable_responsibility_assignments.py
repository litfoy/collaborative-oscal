# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Stable responsibility assignment identity, lifecycle and tombstones
(ADR 0029 §6 D1, §7, §9 item 8, §11, §13.3; milestone 29.1c3).

Operational responsibility assignments (``implementation_responsibilities``) are application
state of the Implementation Register. They are not OSCAL ``responsible-parties`` or
``responsible-roles`` and are never serialized into OSCAL documents; this migration reads and
changes no OSCAL document, property, UUID or digest.

Schema
------
* ``decision_state`` (nullable): ``pending | confirmed | declined`` for named (personal)
  assignments, NULL for role-only assignments (CHECKs ``ck_responsibilities_decision_state``
  and ``ck_responsibilities_decision_shape``). Existing named assignments are classified
  ``pending`` (unconfirmed, ADR 0029 §13.3); no confirmation, decline, actor or time is
  inferred or fabricated.
* ``removed_at`` (nullable): NULL = active; non-NULL = removed (terminal tombstone). Existing
  rows are active. No historical removal is reconstructed (the previous delete-and-recreate
  writer left none).
* ``uq_implementation_responsibility`` (implementation, kind, user, role; NULLs distinct, so
  duplicate role-only rows were possible) is replaced by the tenant-qualified partial unique
  index ``uq_implementation_responsibilities_active`` (tenant, implementation, kind, user,
  role) ``NULLS NOT DISTINCT WHERE removed_at IS NULL``: duplicate active assignments are
  rejected even without an assignee, while removed tombstones do not block a fresh
  assignment with the same logical attributes.
* ``ix_implementation_responsibilities_implementation`` (tenant, implementation) supports
  retained-history lookups and parent FK checks.
* ``fk_responsibilities_implementation`` changes from ``ON DELETE CASCADE`` to
  ``ON DELETE RESTRICT``: deleting an implementation can no longer erase assignment history.
  ``fk_responsibilities_membership`` already restricts membership deletion.
* Trigger ``trg_implementation_responsibility_lifecycle`` (BEFORE INSERT/UPDATE/DELETE, every
  role) and ``trg_implementation_responsibility_no_truncate`` (BEFORE TRUNCATE): identity
  (id, tenant, implementation, kind, user, role) is immutable; removal is NULL → ``now()``
  once and terminal; a removed row cannot change; rows cannot be deleted or truncated;
  a new row cannot be born removed.

  **Pre-activation decision rule (PO decision, 29.1c3).** Before the ADR 0029 Package 2
  activation every named assignment is ``pending`` (also self-assignments). The trigger
  supplies ``pending`` on INSERT and rejects ``confirmed``/``declined`` on INSERT and UPDATE for
  every role through ordinary DML; final decisions can never be reset. Package 2 replaces
  this function atomically with actor-aware enforcement (named active human assignee only,
  no technical actor, self-assignment starts confirmed) together with compatible writers and
  participation capture.

  Function ``protect_implementation_responsibility``: owner-owned, ``SECURITY INVOKER``,
  ``search_path = pg_catalog, pg_temp``, reads no table, no EXECUTE grant.

Preflight (fail closed, never repairs)
--------------------------------------
The affected tables are locked (``SHARE ROW EXCLUSIVE``) and a deterministic preflight
reports schema findings (missing prerequisites, objects of this migration already present)
and data findings (duplicate logical assignments including role-only duplicates,
implementation or membership references outside the assignment's tenant). Each finding names
the code, table, count and up to 20 assignment IDs; never role text, user data or documents.
Any finding aborts the upgrade inside the Alembic transaction; nothing is changed.

Downgrade
---------
Refused while any assignment is removed (tombstone) or carries a decision other than
``pending`` — that history would be destroyed. Otherwise restores the previous schema exactly
(including ``ON DELETE CASCADE`` and the old unique constraint). Pre-release rehearsal tool
only (ADR 0029 §13.5).

Revision ID: a7c3e9f1b5d2
Revises: d9e2a6b4c1f8
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a7c3e9f1b5d2"
down_revision: str | Sequence[str] | None = "d9e2a6b4c1f8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE = "implementation_responsibilities"
SAMPLE_LIMIT = 20
DECISION_STATES = ("pending", "confirmed", "declined")
LOCKED_TABLES = (TABLE, "control_implementations", "tenant_memberships")

IMPLEMENTATION_FK = "fk_responsibilities_implementation"
MEMBERSHIP_FK = "fk_responsibilities_membership"
LEGACY_UNIQUE = "uq_implementation_responsibility"
LEGACY_UNIQUE_COLUMNS = ("implementation_id", "kind", "user_id", "role")
ACTIVE_UNIQUE_INDEX = "uq_implementation_responsibilities_active"
LOOKUP_INDEX = "ix_implementation_responsibilities_implementation"
DECISION_STATE_CHECK = "ck_responsibilities_decision_state"
DECISION_SHAPE_CHECK = "ck_responsibilities_decision_shape"
FUNCTION = "protect_implementation_responsibility"
ROW_TRIGGER = "trg_implementation_responsibility_lifecycle"
TRUNCATE_TRIGGER = "trg_implementation_responsibility_no_truncate"
NEW_COLUMNS = ("decision_state", "removed_at")

REQUIRED_CONSTRAINTS = (IMPLEMENTATION_FK, MEMBERSHIP_FK, "ck_responsibilities_kind")

BUSINESS_FINDINGS: tuple[tuple[str, str, str], ...] = (
    (
        "duplicate_logical_assignment",
        "Two or more assignments share tenant, implementation, kind, assignee (including "
        "no assignee) and role",
        "SELECT r.id FROM implementation_responsibilities r WHERE EXISTS (SELECT 1 FROM "
        "implementation_responsibilities o WHERE o.id <> r.id AND o.tenant_id = r.tenant_id "
        "AND o.implementation_id = r.implementation_id AND o.kind = r.kind "
        "AND o.user_id IS NOT DISTINCT FROM r.user_id AND o.role = r.role)",
    ),
    (
        "assignment_implementation_tenant",
        "Assignment references no implementation of its tenant",
        "SELECT r.id FROM implementation_responsibilities r WHERE NOT EXISTS (SELECT 1 FROM "
        "control_implementations i WHERE i.tenant_id = r.tenant_id "
        "AND i.id = r.implementation_id)",
    ),
    (
        "assignment_membership_tenant",
        "Named assignment references no membership of its tenant",
        "SELECT r.id FROM implementation_responsibilities r WHERE r.user_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM tenant_memberships m WHERE m.tenant_id = r.tenant_id "
        "AND m.user_id = r.user_id)",
    ),
    (
        "assignment_kind",
        "Assignment kind is outside the closed set",
        "SELECT r.id FROM implementation_responsibilities r "
        "WHERE r.kind NOT IN ('accountable', 'responsible', 'participant')",
    ),
)


class ResponsibilityAssignmentPreflightError(RuntimeError):
    """Existing data or schema state is incompatible with stable assignment identity."""


def _count(connection: sa.Connection, sql: str, **params: object) -> int:
    return int(connection.execute(sa.text(sql), params).scalar_one())


def _constraint(connection: sa.Connection, name: str) -> sa.Row | None:
    return connection.execute(
        sa.text(
            "SELECT c.contype, c.confdeltype, "
            "ARRAY(SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(n, i) "
            "JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n "
            "ORDER BY k.i) AS columns "
            "FROM pg_catalog.pg_constraint c "
            "WHERE c.conrelid = to_regclass(:table) AND c.conname = :name"
        ),
        {"table": TABLE, "name": name},
    ).one_or_none()


def schema_findings(connection: sa.Connection) -> list[str]:
    findings: list[str] = []
    if connection.execute(sa.text("SELECT to_regclass(:t)"), {"t": TABLE}).scalar_one() is None:
        return [f"table {TABLE} is missing"]
    for name in REQUIRED_CONSTRAINTS:
        if _constraint(connection, name) is None:
            findings.append(f"prerequisite constraint {TABLE}.{name} is missing")
    legacy = _constraint(connection, LEGACY_UNIQUE)
    if legacy is None or legacy.contype != "u" or tuple(legacy.columns) != LEGACY_UNIQUE_COLUMNS:
        findings.append(f"prerequisite unique constraint {TABLE}.{LEGACY_UNIQUE} is missing")
    for column in NEW_COLUMNS:
        if _count(
            connection,
            "SELECT count(*) FROM pg_catalog.pg_attribute WHERE attrelid = to_regclass(:t) "
            "AND attname = :c AND attnum > 0 AND NOT attisdropped",
            t=TABLE,
            c=column,
        ):
            findings.append(f"column {TABLE}.{column} already exists")
    for name in (DECISION_STATE_CHECK, DECISION_SHAPE_CHECK):
        if _constraint(connection, name) is not None:
            findings.append(f"constraint {TABLE}.{name} already exists")
    for name in (ACTIVE_UNIQUE_INDEX, LOOKUP_INDEX):
        if _count(
            connection,
            "SELECT count(*) FROM pg_catalog.pg_class c WHERE c.relname = :n "
            "AND c.relnamespace = (SELECT relnamespace FROM pg_catalog.pg_class "
            "WHERE oid = to_regclass(:t))",
            n=name,
            t=TABLE,
        ):
            findings.append(f"relation {name} already exists")
    if _count(
        connection,
        "SELECT count(*) FROM pg_catalog.pg_trigger WHERE tgrelid = to_regclass(:t) "
        "AND NOT tgisinternal",
        t=TABLE,
    ):
        findings.append(f"unexpected trigger on {TABLE}")
    if _count(
        connection,
        "SELECT count(*) FROM (SELECT to_regprocedure(:sig) AS f) x WHERE f IS NOT NULL",
        sig=f"{FUNCTION}()",
    ):
        findings.append(f"function {FUNCTION}() already exists")
    return findings


def business_findings(connection: sa.Connection) -> list[tuple[str, int, list[str]]]:
    results: list[tuple[str, int, list[str]]] = []
    for code, _, query in BUSINESS_FINDINGS:
        ids = [
            str(value)
            for value in connection.execute(
                sa.text(f"SELECT x.id FROM ({query}) x ORDER BY x.id::text")  # noqa: S608
            ).scalars()
        ]
        if ids:
            results.append((code, len(ids), ids[:SAMPLE_LIMIT]))
    return results


def preflight(connection: sa.Connection) -> None:
    schema = schema_findings(connection)
    business = [] if any("is missing" in item for item in schema) else business_findings(connection)
    if not (schema or business):
        return
    descriptions = {code: text for code, text, _ in BUSINESS_FINDINGS}
    lines = [f"[schema] {finding}" for finding in schema]
    for code, count, ids in business:
        more = f" (+{count - len(ids)} more)" if count > len(ids) else ""
        lines.append(
            f"[data] {code} ({TABLE}): {descriptions[code]}; {count} record(s); "
            f"ids: {', '.join(ids)}{more}"
        )
    raise ResponsibilityAssignmentPreflightError(
        "Responsibility assignment preflight failed (ADR 0029 §7/§9.8/§13); nothing was "
        "changed. Resolve each finding explicitly — never by automatic repair, deletion, "
        "merge or fabricated history:\n" + "\n".join(lines)
    )


_FUNCTION_BODY = """
    BEGIN
        IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
            RAISE EXCEPTION 'Responsibility assignments are retained history and cannot be deleted'
                USING ERRCODE = 'restrict_violation',
                      CONSTRAINT = 'trg_implementation_responsibility_retained';
        END IF;
        IF TG_OP = 'INSERT' THEN
            IF NEW.removed_at IS NOT NULL THEN
                RAISE EXCEPTION 'A new responsibility assignment cannot be created removed'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_implementation_responsibility_lifecycle';
            END IF;
            IF NEW.user_id IS NOT NULL THEN
                IF NEW.decision_state IS NULL THEN
                    NEW.decision_state := 'pending';
                ELSIF NEW.decision_state <> 'pending' THEN
                    RAISE EXCEPTION
                        'Personal responsibility decisions are not activated (ADR 0029 Package 2)'
                        USING ERRCODE = 'check_violation',
                              CONSTRAINT = 'trg_implementation_responsibility_decision';
                END IF;
            END IF;
            RETURN NEW;
        END IF;
        IF (NEW.id, NEW.tenant_id, NEW.implementation_id, NEW.kind, NEW.user_id, NEW.role)
           IS DISTINCT FROM
           (OLD.id, OLD.tenant_id, OLD.implementation_id, OLD.kind, OLD.user_id, OLD.role) THEN
            RAISE EXCEPTION 'Responsibility assignment identity is immutable'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_implementation_responsibility_identity';
        END IF;
        IF OLD.removed_at IS NOT NULL THEN
            IF (NEW.removed_at, NEW.decision_state)
               IS DISTINCT FROM (OLD.removed_at, OLD.decision_state) THEN
                RAISE EXCEPTION 'A removed responsibility assignment is terminal'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_implementation_responsibility_lifecycle';
            END IF;
            RETURN NEW;
        END IF;
        IF NEW.decision_state IS DISTINCT FROM OLD.decision_state THEN
            IF OLD.decision_state IN ('confirmed', 'declined') THEN
                RAISE EXCEPTION 'A responsibility decision is final'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_implementation_responsibility_decision';
            END IF;
            RAISE EXCEPTION
                'Personal responsibility decisions are not activated (ADR 0029 Package 2)'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_implementation_responsibility_decision';
        END IF;
        IF NEW.removed_at IS NOT NULL AND NEW.removed_at IS DISTINCT FROM now() THEN
            RAISE EXCEPTION 'Removal time is the removing transaction time'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_implementation_responsibility_lifecycle';
        END IF;
        RETURN NEW;
    END;
"""


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(f"LOCK TABLE {', '.join(LOCKED_TABLES)} IN SHARE ROW EXCLUSIVE MODE")
    )
    preflight(connection)

    op.add_column(TABLE, sa.Column("decision_state", sa.String(length=16), nullable=True))
    op.add_column(TABLE, sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True))
    # ADR 0029 §13.3: existing personal assignments are unconfirmed. No trigger exists yet on
    # this table, so no lifecycle rule fires; no other column is changed.
    connection.execute(
        sa.text(f"UPDATE {TABLE} SET decision_state = 'pending' WHERE user_id IS NOT NULL")
    )
    allowed = ", ".join(f"'{value}'" for value in DECISION_STATES)
    op.create_check_constraint(
        DECISION_STATE_CHECK, TABLE, f"decision_state IS NULL OR decision_state IN ({allowed})"
    )
    op.create_check_constraint(
        DECISION_SHAPE_CHECK, TABLE, "(user_id IS NULL) = (decision_state IS NULL)"
    )

    op.drop_constraint(IMPLEMENTATION_FK, TABLE, type_="foreignkey")
    op.create_foreign_key(
        IMPLEMENTATION_FK,
        TABLE,
        "control_implementations",
        ["tenant_id", "implementation_id"],
        ["tenant_id", "id"],
        ondelete="RESTRICT",
    )

    op.drop_constraint(LEGACY_UNIQUE, TABLE, type_="unique")
    op.create_index(
        ACTIVE_UNIQUE_INDEX,
        TABLE,
        ["tenant_id", "implementation_id", "kind", "user_id", "role"],
        unique=True,
        postgresql_where=sa.text("removed_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.create_index(LOOKUP_INDEX, TABLE, ["tenant_id", "implementation_id"])

    op.execute(
        f"CREATE FUNCTION {FUNCTION}() RETURNS trigger LANGUAGE plpgsql "
        f"SET search_path = pg_catalog, pg_temp AS $fn${_FUNCTION_BODY}$fn$"
    )
    op.execute(
        f"CREATE TRIGGER {ROW_TRIGGER} BEFORE INSERT OR UPDATE OR DELETE ON {TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {FUNCTION}()"
    )
    op.execute(
        f"CREATE TRIGGER {TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {TABLE} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {FUNCTION}()"
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text(f"LOCK TABLE {TABLE} IN SHARE ROW EXCLUSIVE MODE"))
    removed = _count(connection, f"SELECT count(*) FROM {TABLE} WHERE removed_at IS NOT NULL")
    decided = _count(
        connection,
        f"SELECT count(*) FROM {TABLE} WHERE decision_state IN ('confirmed', 'declined')",
    )
    if removed or decided:
        raise ResponsibilityAssignmentPreflightError(
            "Refusing to drop retained responsibility assignment history: "
            f"{removed} removed assignment(s), {decided} recorded decision(s)."
        )
    op.execute(f"DROP TRIGGER {TRUNCATE_TRIGGER} ON {TABLE}")
    op.execute(f"DROP TRIGGER {ROW_TRIGGER} ON {TABLE}")
    op.execute(f"DROP FUNCTION {FUNCTION}()")
    op.drop_index(LOOKUP_INDEX, table_name=TABLE)
    op.drop_index(ACTIVE_UNIQUE_INDEX, table_name=TABLE)
    op.create_unique_constraint(LEGACY_UNIQUE, TABLE, list(LEGACY_UNIQUE_COLUMNS))
    op.drop_constraint(IMPLEMENTATION_FK, TABLE, type_="foreignkey")
    op.create_foreign_key(
        IMPLEMENTATION_FK,
        TABLE,
        "control_implementations",
        ["tenant_id", "implementation_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
    )
    op.drop_constraint(DECISION_SHAPE_CHECK, TABLE, type_="check")
    op.drop_constraint(DECISION_STATE_CHECK, TABLE, type_="check")
    op.drop_column(TABLE, "removed_at")
    op.drop_column(TABLE, "decision_state")
