# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Association event ordering by System journal position
(ADR 0029 §7, §10; milestone 29.1c4a, independent architecture review: association event
ordering).

Forward correction of ``c6d4a8e2f0b1``, which is published (committed and pushed) and is
therefore not rewritten. The System-local journal position is the ordering authority for
System-routed facts (ADR 0029 §7: gapless, commit order within a System; §10: cut-offs
through the head position). ``occurred_at`` is database-generated observation metadata
(``clock_timestamp()``): facts may share a timestamp and clock adjustments may invert it
relative to positions, so it never orders facts.

Changes
-------
* ``verify_participation_association`` (owner-defined, SECURITY INVOKER, unchanged
  signature, owner, ACL, trigger and WHEN clause; replaced with ``CREATE OR REPLACE``).
  Unchanged rules: an attach describes an existing association row exactly; all facts of
  one association identity agree on tenant, SSP, implementation and System; nothing is
  attached after a recorded detach (neither reattachment nor a fabricated earlier attach);
  a detach without captured attach stays valid. New rule: once the identity — and
  therefore the tenant-qualified System — agrees, a detach must be positioned after the
  recorded attach (``attach.system_position < detach.system_position``). Previously a
  detach positioned before an already recorded attach was accepted.
* Preflight (fail closed, never repairs): the function must still be the exact
  ``c6d4a8e2f0b1`` definition with its trigger enabled (schema), and no recorded
  attach/detach pair of one identity may violate the position order (data finding
  ``association_detach_not_after_attach``; events are append-only and are never repaired).

Not changed: ``occurred_at`` stays database-generated metadata; at most one attach and one
detach per identity (``uq_participation_events_association``); append-only protections;
no transactional position allocation, no concurrent association serialization (29.1c4b,
TB-ADR29-12) and no operational capture.

Known residual: the preflight of the published ``c6d4a8e2f0b1`` still compares
``occurred_at`` for association facts recorded at ``f3b8c2d6a9e4``. Such facts cannot be
produced operationally (no writer before activation); a database blocked by it must be
resolved explicitly, never by repair.

Downgrade restores the exact ``c6d4a8e2f0b1`` function (refused on drift). It removes only
a structural guarantee; no data is lost or rewritten.

Revision ID: e8b2f4c6d0a3
Revises: c6d4a8e2f0b1
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e8b2f4c6d0a3"
down_revision: str | Sequence[str] | None = "c6d4a8e2f0b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SAMPLE_LIMIT = 20
EVENTS = "participation_events"
FUNCTION = "verify_participation_association"
TRIGGER = "trg_participation_event_association"

# Positions are compared only between facts of one identity in the same tenant-qualified
# System (identity agreement is a precondition, enforced since c6d4a8e2f0b1). Both events of
# a violating pair are reported. occurred_at is deliberately not used.
ORDER_FINDING = (
    "association_detach_not_after_attach",
    "Attach and detach of one association identity whose detach is not positioned after the "
    "attach in the System journal",
    "SELECT e.id FROM participation_events e WHERE e.event_category = 'association' "
    "AND EXISTS (SELECT 1 FROM participation_events o WHERE o.tenant_id = e.tenant_id "
    "AND o.event_category = 'association' AND o.subject_id = e.subject_id AND o.id <> e.id "
    "AND (o.system_security_plan_id, o.implementation_id, o.system_id) "
    "IS NOT DISTINCT FROM (e.system_security_plan_id, e.implementation_id, e.system_id) "
    "AND ((e.operation = 'insert' AND o.operation = 'delete' "
    "AND o.system_position <= e.system_position) "
    "OR (e.operation = 'delete' AND o.operation = 'insert' "
    "AND e.system_position <= o.system_position)))",
)


class AssociationEventOrderPreflightError(RuntimeError):
    """The schema or recorded association facts are incompatible with position ordering."""


def _previous_body(schema: str) -> str:
    """Frozen copy of the c6d4a8e2f0b1 definition (drift check and exact downgrade)."""
    return f"""
    BEGIN
        -- AFTER INSERT (after FK checks) of association facts only (trigger WHEN clause).
        IF NEW.operation = 'insert' AND NOT EXISTS (
            SELECT 1 FROM {schema}.system_security_plan_implementations a
            WHERE a.tenant_id = NEW.tenant_id AND a.id = NEW.subject_id
              AND a.system_security_plan_id = NEW.system_security_plan_id
              AND a.implementation_id = NEW.implementation_id
              AND a.system_id = NEW.system_id) THEN
            RAISE EXCEPTION 'An attach fact must describe an existing SSP association'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_participation_event_association';
        END IF;
        IF EXISTS (
            SELECT 1 FROM {schema}.participation_events e
            WHERE e.tenant_id = NEW.tenant_id AND e.event_category = 'association'
              AND e.subject_id = NEW.subject_id AND e.id <> NEW.id
              AND ((e.system_security_plan_id, e.implementation_id, e.system_id)
                   IS DISTINCT FROM
                   (NEW.system_security_plan_id, NEW.implementation_id, NEW.system_id)
                   OR (NEW.operation = 'insert' AND e.operation = 'delete'))) THEN
            RAISE EXCEPTION
                'Association facts of one identity must agree and never follow a detach'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_participation_event_association';
        END IF;
        RETURN NULL;
    END;
"""


def _ordered_body(schema: str) -> str:
    return f"""
    BEGIN
        -- AFTER INSERT (after FK checks) of association facts only (trigger WHEN clause).
        IF NEW.operation = 'insert' AND NOT EXISTS (
            SELECT 1 FROM {schema}.system_security_plan_implementations a
            WHERE a.tenant_id = NEW.tenant_id AND a.id = NEW.subject_id
              AND a.system_security_plan_id = NEW.system_security_plan_id
              AND a.implementation_id = NEW.implementation_id
              AND a.system_id = NEW.system_id) THEN
            RAISE EXCEPTION 'An attach fact must describe an existing SSP association'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_participation_event_association';
        END IF;
        IF EXISTS (
            SELECT 1 FROM {schema}.participation_events e
            WHERE e.tenant_id = NEW.tenant_id AND e.event_category = 'association'
              AND e.subject_id = NEW.subject_id AND e.id <> NEW.id
              AND (e.system_security_plan_id, e.implementation_id, e.system_id)
                  IS DISTINCT FROM
                  (NEW.system_security_plan_id, NEW.implementation_id, NEW.system_id)) THEN
            RAISE EXCEPTION 'Association facts of one identity must agree'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_participation_event_association';
        END IF;
        -- From here every fact of this identity has the same tenant-qualified System, so
        -- System positions (the ordering authority; observation timestamps are metadata
        -- only and never order facts) are comparable.
        IF NEW.operation = 'insert' AND EXISTS (
            SELECT 1 FROM {schema}.participation_events e
            WHERE e.tenant_id = NEW.tenant_id AND e.event_category = 'association'
              AND e.subject_id = NEW.subject_id AND e.id <> NEW.id
              AND e.operation = 'delete') THEN
            -- Neither a reattachment nor a fabricated attach for a recorded detach.
            RAISE EXCEPTION 'An association identity can never be attached after its detach'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_participation_event_association';
        END IF;
        IF NEW.operation = 'delete' AND EXISTS (
            SELECT 1 FROM {schema}.participation_events e
            WHERE e.tenant_id = NEW.tenant_id AND e.event_category = 'association'
              AND e.subject_id = NEW.subject_id AND e.id <> NEW.id
              AND e.operation = 'insert'
              AND e.system_position >= NEW.system_position) THEN
            RAISE EXCEPTION
                'A detach must be positioned after the attach in the System journal'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_participation_event_association';
        END IF;
        RETURN NULL;
    END;
"""


def _target_schema(connection: sa.Connection) -> str:
    schema = connection.execute(sa.text("SELECT current_schema()")).scalar_one()
    if schema is None:
        raise AssociationEventOrderPreflightError("No current schema; nothing was changed.")
    return connection.dialect.identifier_preparer.quote(schema)


def _function_source(connection: sa.Connection) -> str | None:
    return connection.execute(
        sa.text(
            "SELECT p.prosrc FROM pg_catalog.pg_proc p WHERE p.proname = :n "
            "AND p.pronargs = 0 "
            "AND p.pronamespace = pg_catalog.to_regnamespace(pg_catalog.current_schema())"
        ),
        {"n": FUNCTION},
    ).scalar_one_or_none()


def _trigger_state(connection: sa.Connection) -> str | None:
    return connection.execute(
        sa.text(
            "SELECT tgenabled::text FROM pg_catalog.pg_trigger WHERE tgrelid = to_regclass(:t) "
            "AND tgname = :n AND NOT tgisinternal"
        ),
        {"t": EVENTS, "n": TRIGGER},
    ).scalar_one_or_none()


def schema_findings(connection: sa.Connection, expected_body: str) -> list[str]:
    if connection.execute(sa.text("SELECT to_regclass(:n)"), {"n": EVENTS}).scalar_one() is None:
        return [f"prerequisite table {EVENTS} is missing"]
    findings: list[str] = []
    source = _function_source(connection)
    if source is None:
        findings.append(f"prerequisite function {FUNCTION} is missing")
    elif source != expected_body:
        findings.append(f"function {FUNCTION} differs from its expected definition")
    state = _trigger_state(connection)
    if state != "O":
        findings.append(
            f"prerequisite trigger {EVENTS}.{TRIGGER} is "
            + ("missing" if state is None else "not enabled")
        )
    return findings


def order_findings(connection: sa.Connection) -> tuple[int, list[str]]:
    ids = [
        str(value)
        for value in connection.execute(
            sa.text(f"SELECT x.id FROM ({ORDER_FINDING[2]}) x ORDER BY x.id::text")  # noqa: S608
        ).scalars()
    ]
    return len(ids), ids[:SAMPLE_LIMIT]


def preflight(connection: sa.Connection, schema: str) -> None:
    findings = [f"[schema] {item}" for item in schema_findings(connection, _previous_body(schema))]
    if not any("is missing" in item for item in findings):
        count, ids = order_findings(connection)
        if count:
            code, description, _ = ORDER_FINDING
            more = f" (+{count - len(ids)} more)" if count > len(ids) else ""
            findings.append(
                f"[data] {code} ({EVENTS}): {description}; {count} record(s); "
                f"ids: {', '.join(ids)}{more}"
            )
    if findings:
        raise AssociationEventOrderPreflightError(
            "Association event ordering preflight failed (ADR 0029 §7, §10); nothing was "
            "changed. Participation events are append-only: resolve each finding explicitly — "
            "never by automatic repair, deletion or fabricated history:\n" + "\n".join(findings)
        )


def _replace_function(schema: str, body: str) -> None:
    # CREATE OR REPLACE keeps owner, ACL (no PUBLIC EXECUTE) and the dependent trigger.
    op.execute(
        f"CREATE OR REPLACE FUNCTION {schema}.{FUNCTION}() RETURNS trigger LANGUAGE plpgsql "
        "SECURITY INVOKER SET search_path = pg_catalog, pg_temp "
        f"AS $fn${body}$fn$"
    )


def upgrade() -> None:
    connection = op.get_bind()
    # Blocks concurrent event inserts between verification and replacement.
    connection.execute(sa.text(f"LOCK TABLE {EVENTS} IN SHARE ROW EXCLUSIVE MODE"))
    schema = _target_schema(connection)
    preflight(connection, schema)
    _replace_function(schema, _ordered_body(schema))


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(sa.text(f"LOCK TABLE {EVENTS} IN SHARE ROW EXCLUSIVE MODE"))
    schema = _target_schema(connection)
    findings = schema_findings(connection, _ordered_body(schema))
    if findings:
        raise AssociationEventOrderPreflightError(
            "Refusing to restore the previous association verification; nothing was changed:\n"
            + "\n".join(f"[schema] {item}" for item in findings)
        )
    _replace_function(schema, _previous_body(schema))
