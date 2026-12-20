# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Participation-event structural integrity correction
(ADR 0029 §7, §9.5; milestone 29.1c4a correction pass, review findings F-01, F-02, F-03,
association identity and Product Owner decisions A and B).

Forward correction of the unaccepted foundation ``f3b8c2d6a9e4``; that revision is not
rewritten because its deployment status outside disposable test databases could not be
established. This revision itself was applied only to disposable test databases (the
persistent demo database was verified at ``a7c3e9f1b5d2``), so the approved PO decisions
are integrated here instead of in a further revision. No capture, allocation, activation or
business-row change is introduced; no historical row (System binding, journal fact, OSCAL
document, concurrency token) is rewritten.

Changes
-------
* ``ck_participation_events_binding``: a first-binding fact additionally requires a System
  and a System position (F-01). Together with the existing implementation, subject,
  operation, routing and coverage rules a first binding can no longer describe an unbound
  implementation.
* ``ck_participation_events_changed_columns``: every element is validated individually
  (round trip through the comma-joined form must reproduce the exact array), so an element
  can no longer hide separators or several identifiers (F-03). PO decision A:
  ``changed_columns`` is a set — an identifier may occur at most once (any order; duplicates
  are rejected, never removed). Uniqueness is expressed inside the CHECK (no helper routine,
  so no EXECUTE privilege for business roles): elements are separator-free identifiers, so a
  token repeated in the comma-delimited form is exactly a duplicate element.
* Typed subject references (F-02): ``system_component_id``, ``assessment_plan_id`` and
  ``assessment_result_id`` with CHECKs (set and equal to ``subject_id`` exactly for their
  subject type, NULL otherwise) and composite RESTRICT FKs that include the event System:
  ``system_components (tenant_id, system_id, id)``,
  ``assessment_plans (tenant_id, id, system_id)`` and
  ``assessment_results (tenant_id, id, system_id)`` (new parent key
  ``uq_assessment_results_system``). These subjects have no supported physical deletion.
* Association identity: owner-defined ``verify_participation_association`` (SECURITY
  INVOKER) fires AFTER INSERT of association events, i.e. after FK checks. An attach must
  describe an existing association row exactly (ADR 0029 §7 captures attach from NEW); all
  events of one association identity must agree on SSP, implementation and System; nothing
  can be attached after a detach of the same identity. A detach without a captured attach
  stays valid (legacy associations; no fabricated history). No FK to the deletable
  association row is introduced.
* PO decision B — ``trg_implementation_created_unbound`` (BEFORE INSERT on
  ``control_implementations``, owner-defined ``protect_implementation_created_unbound``,
  SECURITY INVOKER): every implementation is created with ``system_id`` and
  ``system_component_id`` NULL, for every role including the owner. UPDATE is untouched, so
  the write-once NULL->value binding (``trg_implementation_binding_write_once``, 29.1c2)
  remains the single first-binding transition. Existing bound rows are unchanged. The
  runtime column INSERT privileges on both columns are removed by the privilege manifest
  (``app.persistence.database_roles``), not by this migration.

Preflight (fail closed, never repairs): missing prerequisites or already-present objects
(schema) and existing events incompatible with the new rules (data). Existing events cannot
be repaired or deduplicated because events are append-only.

Downgrade: refused while any participation event exists; otherwise restores the exact
``f3b8c2d6a9e4`` schema.

Revision ID: c6d4a8e2f0b1
Revises: f3b8c2d6a9e4
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c6d4a8e2f0b1"
down_revision: str | Sequence[str] | None = "f3b8c2d6a9e4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SAMPLE_LIMIT = 20
EVENTS = "participation_events"
RESULTS = "assessment_results"
ASSOCIATIONS = "system_security_plan_implementations"
IMPLEMENTATIONS = "control_implementations"
LOCKED_TABLES = (
    EVENTS,
    RESULTS,
    "assessment_plans",
    "system_components",
    ASSOCIATIONS,
    IMPLEMENTATIONS,
)
FUNCTION = "verify_participation_association"
TRIGGER = "trg_participation_event_association"
RESULT_SYSTEM_KEY = "uq_assessment_results_system"
UNBOUND_FUNCTION = "protect_implementation_created_unbound"
UNBOUND_TRIGGER = "trg_implementation_created_unbound"
BINDING_TRIGGER = "trg_implementation_binding_write_once"

# (column, CHECK name, FK name, parent table, FK local columns, FK parent columns)
TYPED_REFERENCES = (
    (
        "system_component_id",
        "system_component",
        "ck_participation_events_component",
        "fk_participation_events_component",
        "system_components",
        ("tenant_id", "system_id", "system_component_id"),
        ("tenant_id", "system_id", "id"),
    ),
    (
        "assessment_plan_id",
        "assessment_plan",
        "ck_participation_events_assessment_plan",
        "fk_participation_events_assessment_plan",
        "assessment_plans",
        ("tenant_id", "assessment_plan_id", "system_id"),
        ("tenant_id", "id", "system_id"),
    ),
    (
        "assessment_result_id",
        "assessment_result",
        "ck_participation_events_assessment_result",
        "fk_participation_events_assessment_result",
        RESULTS,
        ("tenant_id", "assessment_result_id", "system_id"),
        ("tenant_id", "id", "system_id"),
    ),
)

# Replaced CHECKs: (name, f3b8c2d6a9e4 definition, corrected definition). The previous
# definitions are frozen copies so that the downgrade restores the exact foundation.
REPLACED_CHECKS = (
    (
        "ck_participation_events_binding",
        "CASE WHEN event_category = 'first_binding' "
        "THEN binding_coverage IS NOT NULL AND binding_coverage IN ('complete', 'gap') "
        "ELSE binding_coverage IS NULL END",
        "CASE WHEN event_category = 'first_binding' "
        "THEN system_id IS NOT NULL AND system_position IS NOT NULL "
        "AND binding_coverage IS NOT NULL AND binding_coverage IN ('complete', 'gap') "
        "ELSE binding_coverage IS NULL END",
    ),
    (
        "ck_participation_events_changed_columns",
        "CASE WHEN event_category = 'content' THEN changed_columns IS NOT NULL "
        "AND coalesce(array_ndims(changed_columns), 1) = 1 "
        "AND array_position(changed_columns, NULL) IS NULL "
        "AND NOT changed_columns && "
        "ARRAY['updated_at', 'updated_by', 'concurrency_version']::text[] "
        "AND (cardinality(changed_columns) = 0 OR array_to_string(changed_columns, ',') "
        "~ '^[a-z][a-z0-9_]*(,[a-z][a-z0-9_]*)*$') "
        "AND (operation <> 'update' OR cardinality(changed_columns) > 0) "
        "ELSE changed_columns IS NULL END",
        "CASE WHEN event_category = 'content' THEN changed_columns IS NOT NULL "
        "AND coalesce(array_ndims(changed_columns), 1) = 1 "
        "AND array_position(changed_columns, NULL) IS NULL "
        "AND NOT changed_columns && "
        "ARRAY['updated_at', 'updated_by', 'concurrency_version']::text[] "
        "AND (cardinality(changed_columns) = 0 OR (array_to_string(changed_columns, ',') "
        "~ '^[a-z][a-z0-9_]*(,[a-z][a-z0-9_]*)*$' "
        "AND string_to_array(array_to_string(changed_columns, ','), ',') = changed_columns "
        "AND (',' || array_to_string(changed_columns, ',') || ',') "
        "!~ ',([a-z][a-z0-9_]*),(.*,)?\\1,')) "
        "AND (operation <> 'update' OR cardinality(changed_columns) > 0) "
        "ELSE changed_columns IS NULL END",
    ),
)


def typed_check(column: str, subject_type: str) -> str:
    return (
        f"CASE WHEN subject_type = '{subject_type}' "
        f"THEN {column} IS NOT NULL AND {column} = subject_id "
        f"ELSE {column} IS NULL END"
    )


REQUIRED_KEYS = (
    ("system_components", "uq_system_components_identity", ("tenant_id", "system_id", "id")),
    ("assessment_plans", "uq_assessment_plans_system", ("tenant_id", "id", "system_id")),
    (RESULTS, "uq_assessment_results_tenant_id", ("tenant_id", "id")),
)
REQUIRED_EVENT_CONSTRAINTS = (
    *(name for name, _, _ in REPLACED_CHECKS),
    "ck_participation_events_position",
    "ck_participation_events_routing",
    "ck_participation_events_implementation",
    "ck_participation_events_plan",
    "uq_participation_events_association",
)

BUSINESS_FINDINGS: tuple[tuple[str, str, str], ...] = (
    (
        "first_binding_unrouted",
        "First-binding fact without System or System position",
        "SELECT e.id FROM participation_events e WHERE e.event_category = 'first_binding' "
        "AND (e.system_id IS NULL OR e.system_position IS NULL)",
    ),
    (
        "changed_columns_malformed",
        "Content fact whose changed columns are not individual column identifiers",
        "SELECT e.id FROM participation_events e WHERE e.event_category = 'content' "
        "AND cardinality(e.changed_columns) > 0 "
        "AND string_to_array(array_to_string(e.changed_columns, ','), ',') "
        "IS DISTINCT FROM e.changed_columns",
    ),
    (
        "changed_columns_duplicate",
        "Content fact naming the same changed column more than once (never deduplicated "
        "retroactively)",
        "SELECT e.id FROM participation_events e WHERE e.changed_columns IS NOT NULL "
        "AND cardinality(e.changed_columns) <> "
        "(SELECT count(DISTINCT c) FROM unnest(e.changed_columns) AS u(c))",
    ),
    (
        "subject_without_typed_reference",
        "Component, Assessment Plan or Assessment Result fact recorded without a verifiable "
        "subject reference (append-only; cannot be completed retroactively)",
        "SELECT e.id FROM participation_events e WHERE e.subject_type IN "
        "('system_component', 'assessment_plan', 'assessment_result')",
    ),
    (
        "association_identity_inconsistent",
        "Association facts of one identity disagree on SSP, implementation or System, or an "
        "attach follows a detach",
        "SELECT e.id FROM participation_events e WHERE e.event_category = 'association' "
        "AND EXISTS (SELECT 1 FROM participation_events o WHERE o.tenant_id = e.tenant_id "
        "AND o.event_category = 'association' AND o.subject_id = e.subject_id "
        "AND o.id <> e.id AND ((o.system_security_plan_id, o.implementation_id, o.system_id) "
        "IS DISTINCT FROM (e.system_security_plan_id, e.implementation_id, e.system_id) "
        "OR (e.operation = 'insert' AND o.operation = 'delete' "
        "AND o.occurred_at <= e.occurred_at)))",
    ),
)


class ParticipationJournalIntegrityPreflightError(RuntimeError):
    """Existing schema or journal rows are incompatible with the integrity correction."""


def _count(connection: sa.Connection, sql: str, **params: object) -> int:
    return int(connection.execute(sa.text(sql), params).scalar_one())


def _constraint_columns(connection: sa.Connection, table: str, name: str) -> tuple[str, ...] | None:
    row = connection.execute(
        sa.text(
            "SELECT ARRAY(SELECT a.attname::text FROM unnest(c.conkey) WITH ORDINALITY k(n, i) "
            "JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = k.n "
            "ORDER BY k.i) FROM pg_catalog.pg_constraint c "
            "WHERE c.conrelid = to_regclass(:table) AND c.conname = :name"
        ),
        {"table": table, "name": name},
    ).one_or_none()
    return None if row is None else tuple(row[0])


def _relation_exists(connection: sa.Connection, name: str) -> bool:
    statement = sa.text("SELECT to_regclass(:n)")
    return connection.execute(statement, {"n": name}).scalar_one() is not None


def _column_exists(connection: sa.Connection, table: str, column: str) -> bool:
    return bool(
        _count(
            connection,
            "SELECT count(*) FROM pg_catalog.pg_attribute WHERE attrelid = to_regclass(:t) "
            "AND attname = :c AND attnum > 0 AND NOT attisdropped",
            t=table,
            c=column,
        )
    )


def _trigger_state(connection: sa.Connection, table: str, name: str) -> str | None:
    return connection.execute(
        sa.text(
            "SELECT tgenabled::text FROM pg_catalog.pg_trigger WHERE tgrelid = to_regclass(:t) "
            "AND tgname = :n AND NOT tgisinternal"
        ),
        {"t": table, "n": name},
    ).scalar_one_or_none()


def _function_exists(connection: sa.Connection, name: str) -> bool:
    return bool(
        _count(
            connection,
            "SELECT count(*) FROM pg_catalog.pg_proc p WHERE p.proname = :n "
            "AND p.pronamespace = pg_catalog.to_regnamespace(pg_catalog.current_schema())",
            n=name,
        )
    )


def schema_findings(connection: sa.Connection) -> list[str]:
    findings: list[str] = []
    for table in sorted({*LOCKED_TABLES, "system_journal_heads"}):
        if not _relation_exists(connection, table):
            findings.append(f"prerequisite table {table} is missing")
    if findings:
        return findings
    for table, name, columns in REQUIRED_KEYS:
        if _constraint_columns(connection, table, name) != columns:
            findings.append(
                f"prerequisite key {table}.{name} ({', '.join(columns)}) is missing "
                "or has different columns"
            )
    for name in REQUIRED_EVENT_CONSTRAINTS:
        present = (
            _relation_exists(connection, name)
            if name.startswith("uq_")
            else _constraint_columns(connection, EVENTS, name) is not None
        )
        if not present:
            findings.append(f"prerequisite constraint {EVENTS}.{name} is missing")
    state = _trigger_state(connection, EVENTS, "trg_participation_event_protect")
    if state != "O":
        findings.append(
            f"prerequisite trigger {EVENTS}.trg_participation_event_protect is "
            + ("missing" if state is None else "not enabled")
        )
    for column, _, check, fk, *_ in TYPED_REFERENCES:
        if _column_exists(connection, EVENTS, column):
            findings.append(f"column {EVENTS}.{column} already exists")
        for name in (check, fk):
            if _constraint_columns(connection, EVENTS, name) is not None:
                findings.append(f"constraint {EVENTS}.{name} already exists")
    if _constraint_columns(connection, RESULTS, RESULT_SYSTEM_KEY) is not None:
        findings.append(f"constraint {RESULTS}.{RESULT_SYSTEM_KEY} already exists")
    if _trigger_state(connection, EVENTS, TRIGGER) is not None:
        findings.append(f"trigger {EVENTS}.{TRIGGER} already exists")
    if _function_exists(connection, FUNCTION):
        findings.append(f"function {FUNCTION} already exists")
    binding = _trigger_state(connection, IMPLEMENTATIONS, BINDING_TRIGGER)
    if binding != "O":
        findings.append(
            f"prerequisite trigger {IMPLEMENTATIONS}.{BINDING_TRIGGER} is "
            + ("missing" if binding is None else "not enabled")
        )
    if _trigger_state(connection, IMPLEMENTATIONS, UNBOUND_TRIGGER) is not None:
        findings.append(f"trigger {IMPLEMENTATIONS}.{UNBOUND_TRIGGER} already exists")
    if _function_exists(connection, UNBOUND_FUNCTION):
        findings.append(f"function {UNBOUND_FUNCTION} already exists")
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
    blocked = any("is missing" in item for item in schema)
    business = [] if blocked else business_findings(connection)
    if not (schema or business):
        return
    descriptions = {code: text for code, text, _ in BUSINESS_FINDINGS}
    lines = [f"[schema] {finding}" for finding in schema]
    for code, count, ids in business:
        more = f" (+{count - len(ids)} more)" if count > len(ids) else ""
        lines.append(
            f"[data] {code} ({EVENTS}): {descriptions[code]}; {count} record(s); "
            f"ids: {', '.join(ids)}{more}"
        )
    raise ParticipationJournalIntegrityPreflightError(
        "Participation-event integrity preflight failed (ADR 0029 §7); nothing was changed. "
        "Participation events are append-only: resolve each finding explicitly — never by "
        "automatic repair, deletion or fabricated history:\n" + "\n".join(lines)
    )


def _function_body(schema: str) -> str:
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


_UNBOUND_FUNCTION_BODY = """
    BEGIN
        -- BEFORE INSERT for every role: the first System binding is always a later
        -- NULL->value UPDATE (trg_implementation_binding_write_once), never part of creation.
        IF NEW.system_id IS NOT NULL OR NEW.system_component_id IS NOT NULL THEN
            RAISE EXCEPTION 'A control implementation must be created unbound'
                USING ERRCODE = 'check_violation',
                      HINT = 'Establish the System binding afterwards (SSP association).',
                      CONSTRAINT = 'trg_implementation_created_unbound';
        END IF;
        RETURN NEW;
    END;
"""


def _target_schema(connection: sa.Connection) -> str:
    schema = connection.execute(sa.text("SELECT current_schema()")).scalar_one()
    if schema is None:
        raise ParticipationJournalIntegrityPreflightError("No current schema; nothing was changed.")
    return connection.dialect.identifier_preparer.quote(schema)


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(f"LOCK TABLE {', '.join(LOCKED_TABLES)} IN SHARE ROW EXCLUSIVE MODE")
    )
    preflight(connection)
    schema = _target_schema(connection)

    for name, _previous, corrected in REPLACED_CHECKS:
        op.drop_constraint(name, EVENTS, type_="check")
        op.create_check_constraint(name, EVENTS, corrected)
    op.create_unique_constraint(RESULT_SYSTEM_KEY, RESULTS, ["tenant_id", "id", "system_id"])
    for column, subject_type, check, fk, parent, local, remote in TYPED_REFERENCES:
        op.add_column(EVENTS, sa.Column(column, sa.Uuid(), nullable=True))
        op.create_check_constraint(check, EVENTS, typed_check(column, subject_type))
        op.create_foreign_key(fk, EVENTS, parent, list(local), list(remote), ondelete="RESTRICT")

    op.execute(
        f"CREATE FUNCTION {schema}.{FUNCTION}() RETURNS trigger LANGUAGE plpgsql "
        "SECURITY INVOKER SET search_path = pg_catalog, pg_temp "
        f"AS $fn${_function_body(schema)}$fn$"
    )
    op.execute(f"REVOKE ALL ON FUNCTION {schema}.{FUNCTION}() FROM PUBLIC")
    op.execute(
        f"CREATE TRIGGER {TRIGGER} AFTER INSERT ON {schema}.{EVENTS} FOR EACH ROW "
        f"WHEN (NEW.event_category = 'association') EXECUTE FUNCTION {schema}.{FUNCTION}()"
    )

    op.execute(
        f"CREATE FUNCTION {schema}.{UNBOUND_FUNCTION}() RETURNS trigger LANGUAGE plpgsql "
        "SECURITY INVOKER SET search_path = pg_catalog, pg_temp "
        f"AS $fn${_UNBOUND_FUNCTION_BODY}$fn$"
    )
    op.execute(f"REVOKE ALL ON FUNCTION {schema}.{UNBOUND_FUNCTION}() FROM PUBLIC")
    op.execute(
        f"CREATE TRIGGER {UNBOUND_TRIGGER} BEFORE INSERT ON {schema}.{IMPLEMENTATIONS} "
        f"FOR EACH ROW EXECUTE FUNCTION {schema}.{UNBOUND_FUNCTION}()"
    )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(f"LOCK TABLE {EVENTS}, {IMPLEMENTATIONS} IN SHARE ROW EXCLUSIVE MODE")
    )
    events = _count(connection, f"SELECT count(*) FROM {EVENTS}")  # noqa: S608
    if events:
        raise ParticipationJournalIntegrityPreflightError(
            "Refusing to remove the participation-event integrity correction: "
            f"{events} participation event(s) exist and would lose verified subject "
            "references or structural guarantees. Nothing was changed."
        )
    op.execute(f"DROP TRIGGER {UNBOUND_TRIGGER} ON {IMPLEMENTATIONS}")
    op.execute(f"DROP FUNCTION {UNBOUND_FUNCTION}()")
    op.execute(f"DROP TRIGGER {TRIGGER} ON {EVENTS}")
    op.execute(f"DROP FUNCTION {FUNCTION}()")
    for column, _subject_type, check, fk, *_ in reversed(TYPED_REFERENCES):
        op.drop_constraint(fk, EVENTS, type_="foreignkey")
        op.drop_constraint(check, EVENTS, type_="check")
        op.drop_column(EVENTS, column)
    op.drop_constraint(RESULT_SYSTEM_KEY, RESULTS, type_="unique")
    for name, previous, _corrected in reversed(REPLACED_CHECKS):
        op.drop_constraint(name, EVENTS, type_="check")
        op.create_check_constraint(name, EVENTS, previous)
