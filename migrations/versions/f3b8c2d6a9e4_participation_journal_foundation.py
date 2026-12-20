# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Participation journal schema and coverage foundation
(ADR 0029 §7, §8, §9, §11, §13; milestone 29.1c4a).

Relational foundation only. No operational participation capture, position allocation,
first-binding capture or publication capture exists after this migration (29.1c4b and
Package 2). The journal stays empty; no participation, actor, binding, publisher, decision,
timestamp or document hash is invented. No OSCAL document, property, UUID or digest is read
or changed. See ``docs/architecture/participation-journal.md``.

Schema
------
* ``system_journal_heads`` (tenant, System, ``last_position BIGINT``, ``coverage_origin``):
  primary key (tenant, System); ``ON DELETE RESTRICT`` composite FK to ``information_systems``.
  Existing Systems receive ``legacy_gap`` heads at position 0. Every System inserted later
  receives the same head in the same statement through the owner-defined initialization
  trigger ``trg_system_journal_head_initialize`` (``SECURITY DEFINER``; the runtime has no
  privilege on the head table). It needs no actor context, creates no event, never assigns
  ``complete`` and does not touch the System row (no token, audit or content change).
* ``participation_events``: one typed, append-only event table with explicit shape CHECKs
  (categories ``content``, ``first_binding``, ``responsibility``, ``association``),
  tenant-qualified FKs (head, implementation, responsibility identity, SSP routing, actor and
  actor kind) and unique keys for System-local positions, at most one first-binding fact
  per implementation and at most one attach/detach fact per association identity.
* ``control_implementations.provenance_complete BOOLEAN NOT NULL DEFAULT false``: constant
  (fast) default — existing rows are classified ``false`` without a row rewrite or UPDATE.
* Supporting parent keys ``uq_user_identities_id_actor_kind`` and
  ``uq_implementation_responsibilities_event_identity``.

Pre-activation enforcement (every role, ordinary DML)
-----------------------------------------------------
* Heads: inserted only as ``legacy_gap`` at 0; tenant, System and coverage origin immutable;
  ``last_position`` cannot change before 29.1c4b replaces the pre-activation rule; deletion
  only of an empty ``legacy_gap`` head and only together with its System in the same
  transaction (deferred constraint trigger ``trg_system_journal_head_required``); no TRUNCATE.
* Events: append-only (no UPDATE, DELETE or TRUNCATE); database-generated ``occurred_at``;
  routing must equal the implementation's durable binding (NULL while unbound); a first
  binding carries the coverage consequence derived from ``provenance_complete``; the
  assignee equals the immutable assignee of the referenced assignment.
* Provenance: ``provenance_complete`` must be ``false`` on INSERT and can never change.

Functions are owner-owned, use ``search_path = pg_catalog, pg_temp``, reference application
tables qualified with the migration's target schema and carry no PUBLIC EXECUTE.

Preflight (fail closed, never repairs)
--------------------------------------
Locks the affected tables (``SHARE ROW EXCLUSIVE``) and reports schema findings (missing
prerequisites, disabled lifecycle protections, objects of this migration already present)
and data findings (binding and association routing inconsistencies, responsibility states
that are impossible before activation). Each data finding names the code, table, count and
up to 20 record IDs. Any finding aborts inside the Alembic transaction; nothing is changed.

Downgrade
---------
Refused while any participation event, allocated position, ``complete`` coverage origin or
complete implementation provenance exists. Otherwise removes the derived pre-activation
classification (empty ``legacy_gap`` heads at position 0, ``false`` provenance) and restores
the exact 29.1c3 schema. Pre-release rehearsal tool only (ADR 0029 §13.5).

Revision ID: f3b8c2d6a9e4
Revises: a7c3e9f1b5d2
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f3b8c2d6a9e4"
down_revision: str | Sequence[str] | None = "a7c3e9f1b5d2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SAMPLE_LIMIT = 20
HEADS = "system_journal_heads"
EVENTS = "participation_events"
IMPLEMENTATIONS = "control_implementations"
RESPONSIBILITIES = "implementation_responsibilities"
SYSTEMS = "information_systems"
PROVENANCE_COLUMN = "provenance_complete"
LOCKED_TABLES = (
    SYSTEMS,
    IMPLEMENTATIONS,
    RESPONSIBILITIES,
    "system_security_plans",
    "system_security_plan_implementations",
    "user_identities",
)

ACTOR_KIND_KEY = ("user_identities", "uq_user_identities_id_actor_kind", ("id", "actor_kind"))
ASSIGNMENT_KEY = (
    RESPONSIBILITIES,
    "uq_implementation_responsibilities_event_identity",
    ("tenant_id", "id", "implementation_id", "kind", "role"),
)

# (function, SECURITY DEFINER)
FUNCTIONS = (
    ("initialize_system_journal_head", True),
    ("protect_system_journal_head", False),
    ("require_system_journal_head", False),
    ("protect_participation_event", False),
    ("protect_implementation_provenance", False),
)
# (table, trigger)
NEW_TRIGGERS = (
    (SYSTEMS, "trg_system_journal_head_initialize"),
    (HEADS, "trg_system_journal_head_protect"),
    (HEADS, "trg_system_journal_head_no_truncate"),
    (HEADS, "trg_system_journal_head_required"),
    (EVENTS, "trg_participation_event_protect"),
    (EVENTS, "trg_participation_event_no_truncate"),
    (IMPLEMENTATIONS, "trg_implementation_provenance"),
)

# (table, unique/primary key name, columns) that the new foreign keys rely on.
REQUIRED_KEYS = (
    (SYSTEMS, "uq_information_systems_tenant_id", ("tenant_id", "id")),
    (IMPLEMENTATIONS, "uq_implementations_tenant_id", ("tenant_id", "id")),
    ("system_security_plans", "uq_system_security_plans_system", ("tenant_id", "id", "system_id")),
)
REQUIRED_COLUMNS = (
    (IMPLEMENTATIONS, "system_id"),
    (IMPLEMENTATIONS, "system_component_id"),
    (RESPONSIBILITIES, "decision_state"),
    (RESPONSIBILITIES, "removed_at"),
    ("user_identities", "actor_kind"),
)
# Accepted lifecycle protections this foundation relies on (must exist and be enabled).
REQUIRED_TRIGGERS = (
    (IMPLEMENTATIONS, "trg_implementation_identity"),
    (IMPLEMENTATIONS, "trg_implementation_binding_write_once"),
    (RESPONSIBILITIES, "trg_implementation_responsibility_lifecycle"),
    (RESPONSIBILITIES, "trg_implementation_responsibility_no_truncate"),
)
REQUIRED_CONSTRAINTS = (
    (IMPLEMENTATIONS, "fk_implementations_system"),
    (IMPLEMENTATIONS, "fk_implementations_system_component"),
    (IMPLEMENTATIONS, "ck_implementation_component_requires_system"),
    ("system_security_plan_implementations", "fk_system_security_plan_implementations_record"),
    (RESPONSIBILITIES, "fk_responsibilities_implementation"),
    (RESPONSIBILITIES, "ck_responsibilities_decision_shape"),
)

# Data findings: (code, table, description, query returning record IDs only).
BUSINESS_FINDINGS: tuple[tuple[str, str, str, str], ...] = (
    (
        "implementation_component_without_system",
        IMPLEMENTATIONS,
        "Implementation is bound to a component but not to a System",
        "SELECT i.id FROM control_implementations i "
        "WHERE i.system_component_id IS NOT NULL AND i.system_id IS NULL",
    ),
    (
        "implementation_system_tenant",
        IMPLEMENTATIONS,
        "Implementation is bound to no System of its tenant",
        "SELECT i.id FROM control_implementations i WHERE i.system_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM information_systems s "
        "WHERE s.tenant_id = i.tenant_id AND s.id = i.system_id)",
    ),
    (
        "implementation_component_system",
        IMPLEMENTATIONS,
        "Implementation component binding belongs to another System or tenant",
        "SELECT i.id FROM control_implementations i WHERE i.system_component_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM system_components c WHERE c.tenant_id = i.tenant_id "
        "AND c.system_id = i.system_id AND c.id = i.system_component_id)",
    ),
    (
        "association_binding",
        "system_security_plan_implementations",
        "SSP association does not match the durable binding of its implementation",
        "SELECT a.id FROM system_security_plan_implementations a WHERE NOT EXISTS ("
        "SELECT 1 FROM control_implementations i WHERE i.tenant_id = a.tenant_id "
        "AND i.id = a.implementation_id AND i.system_id = a.system_id "
        "AND i.system_component_id = a.system_component_id)",
    ),
    (
        "association_plan_system",
        "system_security_plan_implementations",
        "SSP association routes to another System than its SSP",
        "SELECT a.id FROM system_security_plan_implementations a WHERE NOT EXISTS ("
        "SELECT 1 FROM system_security_plans p WHERE p.tenant_id = a.tenant_id "
        "AND p.id = a.system_security_plan_id AND p.system_id = a.system_id)",
    ),
    (
        "assignment_implementation_tenant",
        RESPONSIBILITIES,
        "Assignment references no implementation of its tenant",
        "SELECT r.id FROM implementation_responsibilities r WHERE NOT EXISTS (SELECT 1 FROM "
        "control_implementations i WHERE i.tenant_id = r.tenant_id "
        "AND i.id = r.implementation_id)",
    ),
    (
        "assignment_decision_before_activation",
        RESPONSIBILITIES,
        "Assignment carries a personal decision state that cannot exist before activation",
        "SELECT r.id FROM implementation_responsibilities r WHERE "
        "(r.user_id IS NOT NULL AND r.decision_state IS DISTINCT FROM 'pending') "
        "OR (r.user_id IS NULL AND r.decision_state IS NOT NULL)",
    ),
)


class ParticipationJournalPreflightError(RuntimeError):
    """Existing data or schema state is incompatible with the journal foundation."""


def _count(connection: sa.Connection, sql: str, **params: object) -> int:
    return int(connection.execute(sa.text(sql), params).scalar_one())


def _relation_exists(connection: sa.Connection, name: str) -> bool:
    return (
        connection.execute(sa.text("SELECT to_regclass(:n)"), {"n": name}).scalar_one() is not None
    )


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
    """Missing prerequisites and already-present objects (deterministic order)."""
    findings: list[str] = []
    for table in sorted({*LOCKED_TABLES, "system_components"}):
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
    for table, column in REQUIRED_COLUMNS:
        if not _column_exists(connection, table, column):
            findings.append(f"prerequisite column {table}.{column} is missing")
    for table, name in REQUIRED_CONSTRAINTS:
        if _constraint_columns(connection, table, name) is None:
            findings.append(f"prerequisite constraint {table}.{name} is missing")
    for table, name in REQUIRED_TRIGGERS:
        state = _trigger_state(connection, table, name)
        if state is None:
            findings.append(f"prerequisite trigger {table}.{name} is missing")
        elif state != "O":
            findings.append(f"prerequisite trigger {table}.{name} is not enabled")
    for table in (HEADS, EVENTS):
        if _relation_exists(connection, table):
            findings.append(f"relation {table} already exists")
    if _column_exists(connection, IMPLEMENTATIONS, PROVENANCE_COLUMN):
        findings.append(f"column {IMPLEMENTATIONS}.{PROVENANCE_COLUMN} already exists")
    for table, name, _ in (ACTOR_KIND_KEY, ASSIGNMENT_KEY):
        if _constraint_columns(connection, table, name) is not None:
            findings.append(f"constraint {table}.{name} already exists")
    for table, name in NEW_TRIGGERS:
        if _relation_exists(connection, table) and _trigger_state(connection, table, name):
            findings.append(f"trigger {table}.{name} already exists")
    for name, _ in FUNCTIONS:
        if _function_exists(connection, name):
            findings.append(f"function {name} already exists")
    return findings


def business_findings(connection: sa.Connection) -> list[tuple[str, str, int, list[str]]]:
    results: list[tuple[str, str, int, list[str]]] = []
    for code, table, _, query in BUSINESS_FINDINGS:
        ids = [
            str(value)
            for value in connection.execute(
                sa.text(f"SELECT x.id FROM ({query}) x ORDER BY x.id::text")  # noqa: S608
            ).scalars()
        ]
        if ids:
            results.append((code, table, len(ids), ids[:SAMPLE_LIMIT]))
    return results


def preflight(connection: sa.Connection) -> None:
    schema = schema_findings(connection)
    blocked = any("is missing" in item for item in schema)
    business = [] if blocked else business_findings(connection)
    if not (schema or business):
        return
    descriptions = {code: text for code, _, text, _ in BUSINESS_FINDINGS}
    lines = [f"[schema] {finding}" for finding in schema]
    for code, table, count, ids in business:
        more = f" (+{count - len(ids)} more)" if count > len(ids) else ""
        lines.append(
            f"[data] {code} ({table}): {descriptions[code]}; {count} record(s); "
            f"ids: {', '.join(ids)}{more}"
        )
    raise ParticipationJournalPreflightError(
        "Participation journal foundation preflight failed (ADR 0029 §7/§9/§11/§13); nothing "
        "was changed. Resolve each finding explicitly — never by automatic repair, deletion "
        "or fabricated history:\n" + "\n".join(lines)
    )


# --- Shape constraints of participation_events (mirrored in app.persistence.models) -------

SUBJECT_TYPES = (
    "information_system",
    "system_component",
    "control_implementation",
    "implementation_responsibility",
    "system_security_plan",
    "system_security_plan_implementation",
    "assessment_plan",
    "assessment_result",
)
EVENT_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_participation_events_subject_type",
        "subject_type IN (" + ", ".join(f"'{value}'" for value in SUBJECT_TYPES) + ")",
    ),
    ("ck_participation_events_operation", "operation IN ('insert', 'update', 'delete')"),
    (
        "ck_participation_events_category",
        "event_category IN ('content', 'first_binding', 'responsibility', 'association')",
    ),
    ("ck_participation_events_actor_kind", "actor_kind IN ('human', 'technical')"),
    (
        "ck_participation_events_operation_label",
        "operation_label ~ '^[a-z][a-z0-9_]*([.:][a-z][a-z0-9_]*)*$'",
    ),
    (
        "ck_participation_events_position",
        "(system_id IS NULL) = (system_position IS NULL) "
        "AND (system_position IS NULL OR system_position > 0)",
    ),
    (
        "ck_participation_events_routing",
        "system_id IS NOT NULL OR (implementation_id IS NOT NULL AND subject_type IN "
        "('control_implementation', 'implementation_responsibility'))",
    ),
    (
        "ck_participation_events_subject_category",
        "(event_category = 'content' AND subject_type IN ('information_system', "
        "'system_component', 'control_implementation', 'system_security_plan', "
        "'assessment_plan', 'assessment_result')) "
        "OR (event_category = 'first_binding' AND subject_type = 'control_implementation' "
        "AND operation = 'update') "
        "OR (event_category = 'responsibility' "
        "AND subject_type = 'implementation_responsibility' "
        "AND operation IN ('insert', 'update')) "
        "OR (event_category = 'association' "
        "AND subject_type = 'system_security_plan_implementation' "
        "AND operation IN ('insert', 'delete'))",
    ),
    (
        "ck_participation_events_implementation",
        "CASE WHEN subject_type = 'control_implementation' "
        "THEN implementation_id IS NOT NULL AND implementation_id = subject_id "
        "WHEN subject_type IN ('implementation_responsibility', "
        "'system_security_plan_implementation') THEN implementation_id IS NOT NULL "
        "ELSE implementation_id IS NULL END",
    ),
    (
        "ck_participation_events_system_subject",
        "subject_type <> 'information_system' "
        "OR (system_id IS NOT NULL AND system_id = subject_id)",
    ),
    (
        "ck_participation_events_plan",
        "CASE WHEN subject_type = 'system_security_plan' "
        "THEN system_security_plan_id IS NOT NULL AND system_security_plan_id = subject_id "
        "WHEN subject_type = 'system_security_plan_implementation' "
        "THEN system_security_plan_id IS NOT NULL "
        "ELSE system_security_plan_id IS NULL END",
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
    ),
    (
        "ck_participation_events_binding",
        "CASE WHEN event_category = 'first_binding' "
        "THEN binding_coverage IS NOT NULL AND binding_coverage IN ('complete', 'gap') "
        "ELSE binding_coverage IS NULL END",
    ),
    (
        "ck_participation_events_responsibility",
        "CASE WHEN event_category = 'responsibility' "
        "THEN responsibility_id IS NOT NULL AND responsibility_id = subject_id "
        "AND responsibility_transition IS NOT NULL AND assignment_kind IS NOT NULL "
        "AND assignment_role IS NOT NULL "
        "AND assignment_kind IN ('accountable', 'responsible', 'participant') "
        "AND (old_decision_state IS NULL "
        "OR old_decision_state IN ('pending', 'confirmed', 'declined')) "
        "AND (new_decision_state IS NULL "
        "OR new_decision_state IN ('pending', 'confirmed', 'declined')) "
        "ELSE responsibility_id IS NULL AND responsibility_transition IS NULL "
        "AND assignment_kind IS NULL AND assignment_role IS NULL "
        "AND assignee_user_id IS NULL AND old_decision_state IS NULL "
        "AND new_decision_state IS NULL END",
    ),
    (
        "ck_participation_events_responsibility_transition",
        "event_category <> 'responsibility' OR CASE responsibility_transition "
        "WHEN 'created' THEN operation = 'insert' AND old_decision_state IS NULL "
        "AND CASE WHEN assignee_user_id IS NULL THEN new_decision_state IS NULL "
        "ELSE new_decision_state IS NOT NULL "
        "AND new_decision_state IN ('pending', 'confirmed') END "
        "WHEN 'confirmed' THEN operation = 'update' AND assignee_user_id IS NOT NULL "
        "AND old_decision_state IS NOT NULL AND old_decision_state = 'pending' "
        "AND new_decision_state IS NOT NULL AND new_decision_state = 'confirmed' "
        "WHEN 'declined' THEN operation = 'update' AND assignee_user_id IS NOT NULL "
        "AND old_decision_state IS NOT NULL AND old_decision_state = 'pending' "
        "AND new_decision_state IS NOT NULL AND new_decision_state = 'declined' "
        "WHEN 'removed' THEN operation = 'update' "
        "AND old_decision_state IS NOT DISTINCT FROM new_decision_state "
        "AND (assignee_user_id IS NULL) = (old_decision_state IS NULL) "
        "ELSE false END",
    ),
)
HEAD_CHECKS: tuple[tuple[str, str], ...] = (
    ("ck_system_journal_heads_position", "last_position >= 0"),
    (
        "ck_system_journal_heads_coverage_origin",
        "coverage_origin IN ('legacy_gap', 'complete')",
    ),
)


# --- Functions -------------------------------------------------------------------------------


def _function_bodies(schema: str) -> dict[str, str]:
    """Trigger function bodies with application tables qualified by the target schema."""
    return {
        "initialize_system_journal_head": f"""
    BEGIN
        -- Pre-activation initialization only (ADR 0029 29.1c4a): no actor context, no event,
        -- never complete coverage, no change to the System row.
        INSERT INTO {schema}.system_journal_heads
            (tenant_id, system_id, last_position, coverage_origin)
        VALUES (NEW.tenant_id, NEW.id, 0, 'legacy_gap');
        RETURN NULL;
    END;
""",
        "protect_system_journal_head": """
    BEGIN
        IF TG_OP = 'TRUNCATE' THEN
            RAISE EXCEPTION 'System journal heads cannot be truncated'
                USING ERRCODE = 'restrict_violation',
                      CONSTRAINT = 'trg_system_journal_head_retained';
        END IF;
        IF TG_OP = 'INSERT' THEN
            IF NEW.coverage_origin IS DISTINCT FROM 'legacy_gap'
               OR NEW.last_position IS DISTINCT FROM 0 THEN
                RAISE EXCEPTION
                    'Complete journal coverage and positions are not activated (ADR 0029 Package 2)'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_system_journal_head_pre_activation';
            END IF;
            RETURN NEW;
        END IF;
        IF TG_OP = 'UPDATE' THEN
            IF (NEW.tenant_id, NEW.system_id, NEW.coverage_origin)
               IS DISTINCT FROM (OLD.tenant_id, OLD.system_id, OLD.coverage_origin) THEN
                RAISE EXCEPTION 'Journal head tenant, System and coverage origin are immutable'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_system_journal_head_immutable';
            END IF;
            IF NEW.last_position IS DISTINCT FROM OLD.last_position THEN
                RAISE EXCEPTION
                    'Journal positions are not allocated before activation (ADR 0029 29.1c4b)'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_system_journal_head_pre_activation';
            END IF;
            RETURN NEW;
        END IF;
        IF OLD.coverage_origin IS DISTINCT FROM 'legacy_gap' OR OLD.last_position <> 0 THEN
            RAISE EXCEPTION 'A journal head with coverage or positions is retained history'
                USING ERRCODE = 'restrict_violation',
                      CONSTRAINT = 'trg_system_journal_head_retained';
        END IF;
        RETURN OLD;
    END;
""",
        "require_system_journal_head": f"""
    BEGIN
        IF EXISTS (SELECT 1 FROM {schema}.information_systems s
                   WHERE s.tenant_id = OLD.tenant_id AND s.id = OLD.system_id) THEN
            RAISE EXCEPTION 'Every System requires its journal head'
                USING ERRCODE = 'restrict_violation',
                      CONSTRAINT = 'trg_system_journal_head_required';
        END IF;
        RETURN NULL;
    END;
""",
        "protect_participation_event": f"""
    DECLARE
        bound_system uuid;
        provenance boolean;
        expected_coverage text;
        assignee uuid;
    BEGIN
        IF TG_OP <> 'INSERT' THEN
            RAISE EXCEPTION 'Participation events are append-only'
                USING ERRCODE = 'restrict_violation',
                      CONSTRAINT = 'trg_participation_event_append_only';
        END IF;
        NEW.occurred_at := pg_catalog.clock_timestamp();
        IF NEW.implementation_id IS NOT NULL THEN
            SELECT i.system_id, i.provenance_complete INTO bound_system, provenance
            FROM {schema}.control_implementations i
            WHERE i.tenant_id = NEW.tenant_id AND i.id = NEW.implementation_id;
            IF FOUND THEN
                IF bound_system IS DISTINCT FROM NEW.system_id THEN
                    RAISE EXCEPTION
                        'Participation event routing differs from the implementation binding'
                        USING ERRCODE = 'check_violation',
                              CONSTRAINT = 'trg_participation_event_routing';
                END IF;
                IF provenance THEN
                    expected_coverage := 'complete';
                ELSE
                    expected_coverage := 'gap';
                END IF;
                IF NEW.event_category = 'first_binding'
                   AND NEW.binding_coverage IS NOT NULL
                   AND NEW.binding_coverage <> expected_coverage THEN
                    RAISE EXCEPTION
                        'First-binding coverage must follow the implementation provenance'
                        USING ERRCODE = 'check_violation',
                              CONSTRAINT = 'trg_participation_event_binding_coverage';
                END IF;
            END IF;
        END IF;
        IF NEW.responsibility_id IS NOT NULL THEN
            SELECT r.user_id INTO assignee
            FROM {schema}.implementation_responsibilities r
            WHERE r.tenant_id = NEW.tenant_id AND r.id = NEW.responsibility_id;
            IF FOUND AND assignee IS DISTINCT FROM NEW.assignee_user_id THEN
                RAISE EXCEPTION 'Participation event assignee differs from the assignment'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_participation_event_assignment';
            END IF;
        END IF;
        RETURN NEW;
    END;
""",
        "protect_implementation_provenance": """
    BEGIN
        IF TG_OP = 'INSERT' THEN
            IF NEW.provenance_complete IS DISTINCT FROM false THEN
                RAISE EXCEPTION
                    'Complete implementation provenance is not activated (ADR 0029 Package 2)'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_implementation_provenance';
            END IF;
        ELSIF NEW.provenance_complete IS DISTINCT FROM OLD.provenance_complete THEN
            RAISE EXCEPTION 'Implementation provenance classification is immutable'
                USING ERRCODE = 'check_violation',
                      CONSTRAINT = 'trg_implementation_provenance';
        END IF;
        RETURN NEW;
    END;
""",
    }


def _target_schema(connection: sa.Connection) -> str:
    schema = connection.execute(sa.text("SELECT current_schema()")).scalar_one()
    if schema is None:
        raise ParticipationJournalPreflightError("No current schema; nothing was changed.")
    return connection.dialect.identifier_preparer.quote(schema)


def _create_heads() -> None:
    op.create_table(
        HEADS,
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("system_id", sa.Uuid(), nullable=False),
        sa.Column("last_position", sa.BigInteger(), nullable=False),
        sa.Column("coverage_origin", sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "system_id", name="pk_system_journal_heads"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            [f"{SYSTEMS}.tenant_id", f"{SYSTEMS}.id"],
            name="fk_system_journal_heads_system",
            ondelete="RESTRICT",
        ),
        *(sa.CheckConstraint(sql, name=name) for name, sql in HEAD_CHECKS),
    )


def _create_events() -> None:
    op.create_table(
        EVENTS,
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("system_id", sa.Uuid(), nullable=True),
        sa.Column("system_position", sa.BigInteger(), nullable=True),
        sa.Column("implementation_id", sa.Uuid(), nullable=True),
        sa.Column("subject_type", sa.String(length=48), nullable=False),
        sa.Column("subject_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=8), nullable=False),
        sa.Column("event_category", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("actor_kind", sa.String(length=16), nullable=False),
        sa.Column("operation_label", sa.String(length=128), nullable=False),
        sa.Column("changed_columns", sa.ARRAY(sa.Text()), nullable=True),
        sa.Column("binding_coverage", sa.String(length=16), nullable=True),
        sa.Column("responsibility_id", sa.Uuid(), nullable=True),
        sa.Column("responsibility_transition", sa.String(length=16), nullable=True),
        sa.Column("assignment_kind", sa.String(length=16), nullable=True),
        sa.Column("assignment_role", sa.String(length=255), nullable=True),
        sa.Column("assignee_user_id", sa.Uuid(), nullable=True),
        sa.Column("old_decision_state", sa.String(length=16), nullable=True),
        sa.Column("new_decision_state", sa.String(length=16), nullable=True),
        sa.Column("system_security_plan_id", sa.Uuid(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("clock_timestamp()"),
        ),
        sa.PrimaryKeyConstraint("id", name="pk_participation_events"),
        sa.UniqueConstraint(
            "tenant_id",
            "system_id",
            "system_position",
            name="uq_participation_events_system_position",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_id"],
            [f"{HEADS}.tenant_id", f"{HEADS}.system_id"],
            name="fk_participation_events_head",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "implementation_id"],
            [f"{IMPLEMENTATIONS}.tenant_id", f"{IMPLEMENTATIONS}.id"],
            name="fk_participation_events_implementation",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            [
                "tenant_id",
                "responsibility_id",
                "implementation_id",
                "assignment_kind",
                "assignment_role",
            ],
            [
                f"{RESPONSIBILITIES}.tenant_id",
                f"{RESPONSIBILITIES}.id",
                f"{RESPONSIBILITIES}.implementation_id",
                f"{RESPONSIBILITIES}.kind",
                f"{RESPONSIBILITIES}.role",
            ],
            name="fk_participation_events_responsibility",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_security_plan_id", "system_id"],
            [
                "system_security_plans.tenant_id",
                "system_security_plans.id",
                "system_security_plans.system_id",
            ],
            name="fk_participation_events_plan",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id", "actor_kind"],
            ["user_identities.id", "user_identities.actor_kind"],
            name="fk_participation_events_actor",
            ondelete="RESTRICT",
        ),
        *(sa.CheckConstraint(sql, name=name) for name, sql in EVENT_CHECKS),
    )
    op.create_index(
        "uq_participation_events_first_binding",
        EVENTS,
        ["tenant_id", "implementation_id"],
        unique=True,
        postgresql_where=sa.text("event_category = 'first_binding'"),
    )
    op.create_index(
        "uq_participation_events_association",
        EVENTS,
        ["tenant_id", "subject_id", "operation"],
        unique=True,
        postgresql_where=sa.text("event_category = 'association'"),
    )
    op.create_index(
        "ix_participation_events_implementation", EVENTS, ["tenant_id", "implementation_id"]
    )
    op.create_index("ix_participation_events_actor", EVENTS, ["actor_id"])


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(f"LOCK TABLE {', '.join(LOCKED_TABLES)} IN SHARE ROW EXCLUSIVE MODE")
    )
    preflight(connection)
    schema = _target_schema(connection)

    # Constant default: existing rows read false without a rewrite, UPDATE or trigger.
    op.add_column(
        IMPLEMENTATIONS,
        sa.Column(PROVENANCE_COLUMN, sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    for table, name, columns in (ACTOR_KIND_KEY, ASSIGNMENT_KEY):
        op.create_unique_constraint(name, table, list(columns))
    _create_heads()
    _create_events()

    bodies = _function_bodies(schema)
    for function, definer in FUNCTIONS:
        security = "SECURITY DEFINER" if definer else "SECURITY INVOKER"
        op.execute(
            f"CREATE FUNCTION {schema}.{function}() RETURNS trigger LANGUAGE plpgsql "
            f"{security} SET search_path = pg_catalog, pg_temp AS $fn${bodies[function]}$fn$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION {schema}.{function}() FROM PUBLIC")

    op.execute(
        f"CREATE TRIGGER trg_system_journal_head_protect BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {schema}.{HEADS} FOR EACH ROW EXECUTE FUNCTION {schema}.protect_system_journal_head()"
    )
    op.execute(
        f"CREATE TRIGGER trg_system_journal_head_no_truncate BEFORE TRUNCATE ON {schema}.{HEADS} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {schema}.protect_system_journal_head()"
    )
    op.execute(
        f"CREATE CONSTRAINT TRIGGER trg_system_journal_head_required AFTER DELETE "
        f"ON {schema}.{HEADS} DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
        f"EXECUTE FUNCTION {schema}.require_system_journal_head()"
    )
    op.execute(
        f"CREATE TRIGGER trg_participation_event_protect BEFORE INSERT OR UPDATE OR DELETE "
        f"ON {schema}.{EVENTS} FOR EACH ROW EXECUTE FUNCTION {schema}.protect_participation_event()"
    )
    op.execute(
        f"CREATE TRIGGER trg_participation_event_no_truncate BEFORE TRUNCATE ON {schema}.{EVENTS} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {schema}.protect_participation_event()"
    )

    # ADR 0029 §11/§13.3: existing Systems are legacy; no event, actor or time is invented.
    connection.execute(
        sa.text(
            f"INSERT INTO {schema}.{HEADS} (tenant_id, system_id, last_position, coverage_origin) "  # noqa: S608
            f"SELECT tenant_id, id, 0, 'legacy_gap' FROM {schema}.{SYSTEMS}"
        )
    )
    op.execute(
        f"CREATE TRIGGER trg_system_journal_head_initialize AFTER INSERT ON {schema}.{SYSTEMS} "
        f"FOR EACH ROW EXECUTE FUNCTION {schema}.initialize_system_journal_head()"
    )
    op.execute(
        f"CREATE TRIGGER trg_implementation_provenance BEFORE INSERT OR UPDATE "
        f"ON {schema}.{IMPLEMENTATIONS} FOR EACH ROW "
        f"EXECUTE FUNCTION {schema}.protect_implementation_provenance()"
    )

    systems = _count(connection, f"SELECT count(*) FROM {schema}.{SYSTEMS}")  # noqa: S608
    heads = _count(
        connection,
        f"SELECT count(*) FROM {schema}.{HEADS} h JOIN {schema}.{SYSTEMS} s "  # noqa: S608
        "ON s.tenant_id = h.tenant_id AND s.id = h.system_id "
        "WHERE h.last_position = 0 AND h.coverage_origin = 'legacy_gap'",
    )
    if heads != systems:
        raise ParticipationJournalPreflightError(
            f"Journal head initialization postcondition failed: {systems} System(s), "
            f"{heads} legacy_gap head(s); nothing was changed."
        )


def downgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(f"LOCK TABLE {EVENTS}, {HEADS}, {IMPLEMENTATIONS} IN SHARE ROW EXCLUSIVE MODE")
    )
    events = _count(connection, f"SELECT count(*) FROM {EVENTS}")  # noqa: S608
    positions = _count(connection, f"SELECT count(*) FROM {HEADS} WHERE last_position <> 0")  # noqa: S608
    complete = _count(
        connection,
        f"SELECT count(*) FROM {HEADS} WHERE coverage_origin <> 'legacy_gap'",  # noqa: S608
    )
    provenance = _count(
        connection,
        f"SELECT count(*) FROM {IMPLEMENTATIONS} WHERE {PROVENANCE_COLUMN}",  # noqa: S608
    )
    if events or positions or complete or provenance:
        raise ParticipationJournalPreflightError(
            "Refusing to drop the participation journal foundation: "
            f"{events} participation event(s), {positions} head(s) with allocated positions, "
            f"{complete} head(s) with complete coverage origin, {provenance} implementation(s) "
            "with complete provenance. Nothing was changed."
        )
    for table, trigger in reversed(NEW_TRIGGERS):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
    for function, _ in reversed(FUNCTIONS):
        op.execute(f"DROP FUNCTION {function}()")
    op.drop_table(EVENTS)
    op.drop_table(HEADS)
    for table, name, _ in reversed((ACTOR_KIND_KEY, ASSIGNMENT_KEY)):
        op.drop_constraint(name, table, type_="unique")
    op.drop_column(IMPLEMENTATIONS, PROVENANCE_COLUMN)
