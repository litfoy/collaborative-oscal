# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Relational integrity of the SSP/AP/AR chain and the assessment-type schema
(ADR 0029 §4, §9 items 1–6, §11, §13.3; milestone 29.1c2).

OSCAL defines the document relationships (SSP ``import-profile``, AP ``import-ssp``,
AR ``import-ap``); this migration only makes the *persisted relational* references a
consistent, tenant-qualified, version-specific chain. No OSCAL document, property, UUID,
``metadata.version`` or digest is read for enforcement or changed.

Additive schema
---------------
* Exact, non-partial parent keys for composite foreign keys (existing keys reused where
  their column set already matches exactly):

  - ``uq_system_security_plans_system`` (tenant_id, id, system_id)
  - ``uq_system_security_plans_baseline`` (tenant_id, id, catalog_id, revision_id)
  - ``uq_assessment_plans_system`` (tenant_id, id, system_id)
  - ``uq_assessment_plans_version_pin`` (tenant_id, id, system_security_plan_version_id,
    assessment_type)
  - ``uq_assessment_results_plan_version`` (tenant_id, id, assessment_plan_version_id)
  - reused: ``uq_system_security_plan_versions_identity`` and
    ``uq_assessment_plan_versions_identity`` (tenant_id, id, parent_id).

* Composite foreign keys (``ON DELETE RESTRICT``, ``ON UPDATE NO ACTION``):

  - SSP version (tenant, ssp, catalog, revision) → SSP baseline (§9.1)
  - AP (tenant, ssp, system) → SSP; AP (tenant, ssp_version, ssp) → SSP version (§9.1)
  - AP version (tenant, ap, ssp_version, assessment_type) → AP (§9.2)
  - AR (tenant, ap, system) → AP; AR (tenant, ap_version, ap) → AP version (§9.3)
  - AR version (tenant, ar, ap_version) → AR (§9.4)

* ``assessment_type`` on ``assessment_plans`` and ``assessment_plan_versions``: NOT NULL,
  closed CHECK (``self_assessment``, ``independence_claimed``, ``legacy_unclassified``),
  **no column default**. Existing rows are classified ``legacy_unclassified`` through a
  catalog-only fast default that is dropped immediately afterwards: no row is rewritten and
  no row trigger fires, so historical JSON, digests, UUIDs, timestamps and attributions stay
  unchanged (§11).

  **Pre-activation transition (PO decision A, 29.1c2).** There is no database default and no
  insert trigger: every writer must supply the type explicitly (NULL is rejected). Until the
  Package 2 coordinated activation the only supported writer, the Assessment Plan service,
  classifies new APs server-side as ``legacy_unclassified`` — never ``self_assessment`` and
  never caller-selectable. At activation (ADR 0029 §13.3) every AP existing at that point is
  therefore legacy, and Package 2 adds the §4 trigger rejecting NULL/legacy AP inserts and
  switches the writer to ``self_assessment`` (TB-ADR29-10).

* Triggers (``SECURITY INVOKER``, fixed ``search_path = pg_catalog, pg_temp``, no table
  access, no EXECUTE grant):

  - ``trg_implementation_binding_write_once``: ``control_implementations.system_id`` and
    ``system_component_id`` each permit NULL → value once; never substitution or clearing
    (§9.5, TB-ADR29-03).
  - ``trg_system_security_plan_context_immutable``: SSP id, tenant, System and baseline
    cannot move.
  - ``trg_assessment_plan_type_immutable``: the AP type never changes (§4).
  - ``trg_assessment_result_origin_immutable``: ADR 0023 import provenance (source UUID,
    source digest, submission facts), creator and creation time, id and tenant of an AR are
    immutable after creation, so provenance can be neither replaced, removed, partially
    changed nor added to a native AR (§9.4).

Preflight (fail closed, never repairs)
--------------------------------------
Before any change the affected tables are locked (``SHARE ROW EXCLUSIVE``: reads continue,
writes wait) and a deterministic preflight reports

* *schema* findings: reused prerequisite keys/triggers that are missing, or objects this
  migration adds that already exist (unexpected partial state);
* *business-data* findings: crossed or cross-tenant SSP/System, SSP baseline, AP/SSP-version,
  AP-version, AR/AP-version and AR-version references, invalid System/component bindings,
  association/binding mismatches, organization-scope mismatches of bound implementations,
  and incomplete or malformed AR import provenance (exactly the ADR 0023 completeness and
  digest-format contract; the JSON content of ``source_provenance`` is not interpreted).

Each finding names the table, the count and up to 20 record IDs; no document content. Any
finding aborts the upgrade; Alembic's transaction rolls back every change. Nothing is
repaired, deleted, merged, inferred or fabricated.

Downgrade
---------
Refused while any Assessment Plan carries a classification other than
``legacy_unclassified`` (that information would be lost). Otherwise the added constraints,
triggers and columns are removed; no historical row value is changed. Downgrading removes
the integrity protections and is only a pre-release rehearsal tool (ADR 0029 §13.5: no
downgrade to unprotected writers on live data).

Revision ID: d9e2a6b4c1f8
Revises: c8d1e4f7a2b9
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "d9e2a6b4c1f8"
down_revision: str | Sequence[str] | None = "c8d1e4f7a2b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ASSESSMENT_TYPES = ("self_assessment", "independence_claimed", "legacy_unclassified")
LEGACY_ASSESSMENT_TYPE = "legacy_unclassified"
SAMPLE_LIMIT = 20

LOCKED_TABLES = (
    "information_systems",
    "system_components",
    "control_implementations",
    "system_security_plans",
    "system_security_plan_implementations",
    "system_security_plan_versions",
    "assessment_plans",
    "assessment_plan_versions",
    "assessment_results",
    "assessment_result_versions",
)

# (table, constraint name, columns): existing parent keys reused by the composite FKs.
REUSED_UNIQUE_KEYS = (
    (
        "system_security_plan_versions",
        "uq_system_security_plan_versions_identity",
        ("tenant_id", "id", "system_security_plan_id"),
    ),
    (
        "assessment_plan_versions",
        "uq_assessment_plan_versions_identity",
        ("tenant_id", "id", "assessment_plan_id"),
    ),
)
# Existing protections that this milestone relies on and must not be missing.
REQUIRED_CONSTRAINTS = (
    ("control_implementations", "ck_implementation_component_requires_system"),
    ("control_implementations", "fk_implementations_system"),
    ("control_implementations", "fk_implementations_system_component"),
    ("assessment_results", "ck_assessment_results_source_import_completeness"),
    ("assessment_results", "ck_assessment_results_source_content_sha256_format"),
)
REQUIRED_INDEXES = (("assessment_results", "uq_assessment_results_source_document_uuid"),)
REQUIRED_TRIGGERS = (
    ("control_implementations", "trg_implementation_identity"),
    ("system_security_plan_versions", "trg_system_security_plan_version_immutable"),
    ("assessment_plans", "trg_assessment_plan_context_immutable"),
    ("assessment_plan_versions", "trg_assessment_plan_version_immutable"),
    ("assessment_results", "trg_assessment_result_context_immutable"),
    ("assessment_result_versions", "trg_assessment_result_version_immutable"),
)

NEW_UNIQUE_KEYS = (
    ("system_security_plans", "uq_system_security_plans_system", ("tenant_id", "id", "system_id")),
    (
        "system_security_plans",
        "uq_system_security_plans_baseline",
        ("tenant_id", "id", "catalog_id", "revision_id"),
    ),
    ("assessment_plans", "uq_assessment_plans_system", ("tenant_id", "id", "system_id")),
    (
        "assessment_plans",
        "uq_assessment_plans_version_pin",
        ("tenant_id", "id", "system_security_plan_version_id", "assessment_type"),
    ),
    (
        "assessment_results",
        "uq_assessment_results_plan_version",
        ("tenant_id", "id", "assessment_plan_version_id"),
    ),
)
# (table, name, local columns, referenced table, referenced columns)
NEW_FOREIGN_KEYS = (
    (
        "system_security_plan_versions",
        "fk_system_security_plan_versions_plan_baseline",
        ("tenant_id", "system_security_plan_id", "catalog_id", "revision_id"),
        "system_security_plans",
        ("tenant_id", "id", "catalog_id", "revision_id"),
    ),
    (
        "assessment_plans",
        "fk_assessment_plans_ssp_system",
        ("tenant_id", "system_security_plan_id", "system_id"),
        "system_security_plans",
        ("tenant_id", "id", "system_id"),
    ),
    (
        "assessment_plans",
        "fk_assessment_plans_ssp_version_pin",
        ("tenant_id", "system_security_plan_version_id", "system_security_plan_id"),
        "system_security_plan_versions",
        ("tenant_id", "id", "system_security_plan_id"),
    ),
    (
        "assessment_plan_versions",
        "fk_assessment_plan_versions_plan_pin",
        ("tenant_id", "assessment_plan_id", "system_security_plan_version_id", "assessment_type"),
        "assessment_plans",
        ("tenant_id", "id", "system_security_plan_version_id", "assessment_type"),
    ),
    (
        "assessment_results",
        "fk_assessment_results_plan_system",
        ("tenant_id", "assessment_plan_id", "system_id"),
        "assessment_plans",
        ("tenant_id", "id", "system_id"),
    ),
    (
        "assessment_results",
        "fk_assessment_results_plan_version_pin",
        ("tenant_id", "assessment_plan_version_id", "assessment_plan_id"),
        "assessment_plan_versions",
        ("tenant_id", "id", "assessment_plan_id"),
    ),
    (
        "assessment_result_versions",
        "fk_assessment_result_versions_result_pin",
        ("tenant_id", "assessment_result_id", "assessment_plan_version_id"),
        "assessment_results",
        ("tenant_id", "id", "assessment_plan_version_id"),
    ),
)
TYPE_TABLES = ("assessment_plans", "assessment_plan_versions")
TYPE_CHECKS = (
    ("assessment_plans", "ck_assessment_plans_assessment_type"),
    ("assessment_plan_versions", "ck_assessment_plan_versions_assessment_type"),
)
# (table, trigger, function, timing)
NEW_TRIGGERS = (
    (
        "control_implementations",
        "trg_implementation_binding_write_once",
        "protect_implementation_binding",
        "BEFORE UPDATE",
    ),
    (
        "system_security_plans",
        "trg_system_security_plan_context_immutable",
        "protect_system_security_plan_context",
        "BEFORE UPDATE",
    ),
    (
        "assessment_plans",
        "trg_assessment_plan_type_immutable",
        "protect_assessment_plan_type",
        "BEFORE UPDATE",
    ),
    (
        "assessment_results",
        "trg_assessment_result_origin_immutable",
        "protect_assessment_result_origin",
        "BEFORE UPDATE",
    ),
)

# Business-data findings. Every query is tenant-qualified, so a cross-tenant reference is
# reported as a missing parent. Queries return record IDs only (no document content).
BUSINESS_FINDINGS: tuple[tuple[str, str, str, str], ...] = (
    (
        "ssp_system",
        "system_security_plans",
        "SSP references no System of its tenant",
        "SELECT p.id FROM system_security_plans p WHERE NOT EXISTS (SELECT 1 FROM "
        "information_systems s WHERE s.tenant_id = p.tenant_id AND s.id = p.system_id)",
    ),
    (
        "ssp_version_parent_baseline",
        "system_security_plan_versions",
        "SSP version catalog/revision differs from its parent SSP baseline (or parent missing)",
        "SELECT v.id FROM system_security_plan_versions v WHERE NOT EXISTS (SELECT 1 FROM "
        "system_security_plans p WHERE p.tenant_id = v.tenant_id "
        "AND p.id = v.system_security_plan_id AND p.catalog_id = v.catalog_id "
        "AND p.revision_id = v.revision_id)",
    ),
    (
        "ap_ssp_system",
        "assessment_plans",
        "Assessment Plan SSP does not belong to the plan's System (crossed or cross-tenant)",
        "SELECT a.id FROM assessment_plans a WHERE NOT EXISTS (SELECT 1 FROM "
        "system_security_plans p WHERE p.tenant_id = a.tenant_id "
        "AND p.id = a.system_security_plan_id AND p.system_id = a.system_id)",
    ),
    (
        "ap_ssp_version_pin",
        "assessment_plans",
        "Assessment Plan SSP version does not belong to the plan's SSP (crossed or cross-tenant)",
        "SELECT a.id FROM assessment_plans a WHERE NOT EXISTS (SELECT 1 FROM "
        "system_security_plan_versions v WHERE v.tenant_id = a.tenant_id "
        "AND v.id = a.system_security_plan_version_id "
        "AND v.system_security_plan_id = a.system_security_plan_id)",
    ),
    (
        "ap_version_plan_pin",
        "assessment_plan_versions",
        "Assessment Plan version SSP-version pin differs from its parent plan (or parent missing)",
        "SELECT v.id FROM assessment_plan_versions v WHERE NOT EXISTS (SELECT 1 FROM "
        "assessment_plans a WHERE a.tenant_id = v.tenant_id AND a.id = v.assessment_plan_id "
        "AND a.system_security_plan_version_id = v.system_security_plan_version_id)",
    ),
    (
        "ar_plan_system",
        "assessment_results",
        "Assessment Result plan does not belong to the result's System (crossed or cross-tenant)",
        "SELECT r.id FROM assessment_results r WHERE NOT EXISTS (SELECT 1 FROM "
        "assessment_plans a WHERE a.tenant_id = r.tenant_id AND a.id = r.assessment_plan_id "
        "AND a.system_id = r.system_id)",
    ),
    (
        "ar_plan_version_pin",
        "assessment_results",
        "Assessment Result plan version does not belong to the result's plan",
        "SELECT r.id FROM assessment_results r WHERE NOT EXISTS (SELECT 1 FROM "
        "assessment_plan_versions v WHERE v.tenant_id = r.tenant_id "
        "AND v.id = r.assessment_plan_version_id AND v.assessment_plan_id = r.assessment_plan_id)",
    ),
    (
        "ar_version_result_pin",
        "assessment_result_versions",
        "Assessment Result version plan-version pin differs from its parent result",
        "SELECT v.id FROM assessment_result_versions v WHERE NOT EXISTS (SELECT 1 FROM "
        "assessment_results r WHERE r.tenant_id = v.tenant_id AND r.id = v.assessment_result_id "
        "AND r.assessment_plan_version_id = v.assessment_plan_version_id)",
    ),
    (
        "implementation_component_without_system",
        "control_implementations",
        "Implementation is bound to a component but not to a System",
        "SELECT i.id FROM control_implementations i "
        "WHERE i.system_component_id IS NOT NULL AND i.system_id IS NULL",
    ),
    (
        "implementation_system",
        "control_implementations",
        "Implementation is bound to a System that does not exist in its tenant",
        "SELECT i.id FROM control_implementations i WHERE i.system_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM information_systems s WHERE s.tenant_id = i.tenant_id "
        "AND s.id = i.system_id)",
    ),
    (
        "implementation_component_system",
        "control_implementations",
        "Implementation component does not belong to the bound System",
        "SELECT i.id FROM control_implementations i WHERE i.system_component_id IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM system_components c WHERE c.tenant_id = i.tenant_id "
        "AND c.system_id = i.system_id AND c.id = i.system_component_id)",
    ),
    (
        "implementation_organization_scope",
        "control_implementations",
        "Bound implementation organization differs from the System organization (ADR 0017)",
        "SELECT i.id FROM control_implementations i JOIN information_systems s "
        "ON s.tenant_id = i.tenant_id AND s.id = i.system_id "
        "WHERE i.organization_id IS NOT NULL "
        "AND i.organization_id IS DISTINCT FROM s.organization_id",
    ),
    (
        "ssp_association_binding",
        "system_security_plan_implementations",
        "SSP association differs from the implementation binding or the SSP context",
        "SELECT a.id FROM system_security_plan_implementations a WHERE NOT EXISTS ("
        "SELECT 1 FROM control_implementations i WHERE i.tenant_id = a.tenant_id "
        "AND i.id = a.implementation_id AND i.system_id = a.system_id "
        "AND i.system_component_id = a.system_component_id AND i.catalog_id = a.catalog_id "
        "AND i.revision_id = a.revision_id AND i.oscal_control_id = a.oscal_control_id) "
        "OR NOT EXISTS (SELECT 1 FROM system_security_plans p WHERE p.tenant_id = a.tenant_id "
        "AND p.id = a.system_security_plan_id AND p.system_id = a.system_id "
        "AND p.catalog_id = a.catalog_id AND p.revision_id = a.revision_id)",
    ),
    (
        "ar_import_provenance",
        "assessment_results",
        "Assessment Result import provenance is incomplete or malformed (ADR 0023 contract)",
        # Exactly the persisted ADR 0023 contract (completeness and digest format CHECKs of
        # migration c92e1b7d4f33), re-evaluated in case those CHECKs were removed or not
        # validated. The content of source_provenance (e.g. submitted_by vs. created_by) is
        # deliberately NOT checked: ADR 0023 defines no such persisted invariant, and 29.1c2
        # must not reject historical rows that were valid under it.
        "SELECT r.id FROM assessment_results r WHERE NOT ("
        "((r.source_document_uuid IS NULL AND r.source_content_sha256 IS NULL "
        "AND r.source_provenance IS NULL) OR ("
        "r.source_document_uuid IS NOT NULL AND r.source_content_sha256 IS NOT NULL "
        "AND r.source_provenance IS NOT NULL)) "
        "AND (r.source_content_sha256 IS NULL OR r.source_content_sha256 ~ '^[0-9a-f]{64}$'))",
    ),
)


class RelationalIntegrityPreflightError(RuntimeError):
    """Existing data or schema state is incompatible with the ADR 0029 §9 invariants."""


def _exists(connection: sa.Connection, sql: str, **params: object) -> bool:
    return bool(connection.execute(sa.text(sql), params).scalar_one())


def _constraint_exists(connection: sa.Connection, table: str, name: str) -> bool:
    return _exists(
        connection,
        "SELECT count(*) FROM pg_catalog.pg_constraint "
        "WHERE conrelid = to_regclass(:table) AND conname = :name",
        table=table,
        name=name,
    )


def _unique_key_columns(connection: sa.Connection, table: str, name: str) -> set[str] | None:
    rows = connection.execute(
        sa.text(
            "SELECT a.attname FROM pg_catalog.pg_constraint c "
            "JOIN pg_catalog.pg_attribute a ON a.attrelid = c.conrelid "
            "AND a.attnum = ANY (c.conkey) "
            "WHERE c.conrelid = to_regclass(:table) AND c.conname = :name "
            "AND c.contype IN ('u', 'p') AND NOT c.condeferrable"
        ),
        {"table": table, "name": name},
    ).scalars()
    columns = set(rows)
    return columns or None


def _trigger_exists(connection: sa.Connection, table: str, name: str) -> bool:
    return _exists(
        connection,
        "SELECT count(*) FROM pg_catalog.pg_trigger "
        "WHERE tgrelid = to_regclass(:table) AND tgname = :name AND NOT tgisinternal",
        table=table,
        name=name,
    )


def _column_exists(connection: sa.Connection, table: str, column: str) -> bool:
    return _exists(
        connection,
        "SELECT count(*) FROM pg_catalog.pg_attribute WHERE attrelid = to_regclass(:table) "
        "AND attname = :column AND attnum > 0 AND NOT attisdropped",
        table=table,
        column=column,
    )


def _function_exists(connection: sa.Connection, name: str) -> bool:
    return _exists(
        connection,
        "SELECT count(*) FROM (SELECT to_regprocedure(:sig) AS f) x WHERE f IS NOT NULL",
        sig=f"{name}()",
    )


def schema_findings(connection: sa.Connection) -> list[str]:
    """Missing prerequisites and already-present objects (unexpected partial state)."""
    findings: list[str] = []
    for table, name, columns in REUSED_UNIQUE_KEYS:
        actual = _unique_key_columns(connection, table, name)
        if actual != set(columns):
            findings.append(
                f"prerequisite unique key {table}.{name} ({', '.join(columns)}) is missing "
                "or has different columns"
            )
    for table, name in REQUIRED_CONSTRAINTS:
        if not _constraint_exists(connection, table, name):
            findings.append(f"prerequisite constraint {table}.{name} is missing")
    for table, name in REQUIRED_INDEXES:
        if not _exists(
            connection,
            "SELECT count(*) FROM pg_catalog.pg_index i JOIN pg_catalog.pg_class c "
            "ON c.oid = i.indexrelid WHERE i.indrelid = to_regclass(:table) "
            "AND c.relname = :name AND i.indisunique",
            table=table,
            name=name,
        ):
            findings.append(f"prerequisite unique index {table}.{name} is missing")
    for table, name in REQUIRED_TRIGGERS:
        if not _trigger_exists(connection, table, name):
            findings.append(f"prerequisite trigger {table}.{name} is missing")
    for table in TYPE_TABLES:
        if _column_exists(connection, table, "assessment_type"):
            findings.append(f"column {table}.assessment_type already exists")
    for table, name, _ in NEW_UNIQUE_KEYS:
        if _constraint_exists(connection, table, name):
            findings.append(f"constraint {table}.{name} already exists")
    for table, name, *_ in NEW_FOREIGN_KEYS:
        if _constraint_exists(connection, table, name):
            findings.append(f"constraint {table}.{name} already exists")
    for table, name, function, _ in NEW_TRIGGERS:
        if _trigger_exists(connection, table, name):
            findings.append(f"trigger {table}.{name} already exists")
        if _function_exists(connection, function):
            findings.append(f"function {function}() already exists")
    return findings


def business_findings(connection: sa.Connection) -> list[tuple[str, str, int, list[str]]]:
    """``(code, table, count, sample IDs)`` for every violated business-data invariant."""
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
    business = business_findings(connection)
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
    raise RelationalIntegrityPreflightError(
        "Relational integrity preflight failed (ADR 0029 §9/§13); nothing was changed. "
        "Resolve each finding explicitly — never by automatic repair, deletion, merge or "
        "fabricated history:\n" + "\n".join(lines)
    )


_TRIGGER_FUNCTIONS = {
    "protect_implementation_binding": """
        BEGIN
            IF OLD.system_id IS NOT NULL AND NEW.system_id IS DISTINCT FROM OLD.system_id THEN
                RAISE EXCEPTION 'Implementation System binding is write-once'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_implementation_binding_write_once';
            END IF;
            IF OLD.system_component_id IS NOT NULL
               AND NEW.system_component_id IS DISTINCT FROM OLD.system_component_id THEN
                RAISE EXCEPTION 'Implementation component binding is write-once'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_implementation_binding_write_once';
            END IF;
            RETURN NEW;
        END;
    """,
    "protect_system_security_plan_context": """
        BEGIN
            IF (NEW.id, NEW.tenant_id, NEW.system_id, NEW.catalog_id, NEW.revision_id)
               IS DISTINCT FROM
               (OLD.id, OLD.tenant_id, OLD.system_id, OLD.catalog_id, OLD.revision_id) THEN
                RAISE EXCEPTION 'System Security Plan identity, System and baseline are immutable'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_system_security_plan_context_immutable';
            END IF;
            RETURN NEW;
        END;
    """,
    "protect_assessment_plan_type": """
        BEGIN
            IF NEW.assessment_type IS DISTINCT FROM OLD.assessment_type THEN
                RAISE EXCEPTION 'Assessment Plan assessment type is immutable'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_assessment_plan_type_immutable';
            END IF;
            RETURN NEW;
        END;
    """,
    "protect_assessment_result_origin": """
        BEGIN
            IF (NEW.id, NEW.tenant_id, NEW.source_document_uuid, NEW.source_content_sha256,
                NEW.source_provenance, NEW.created_by, NEW.created_at)
               IS DISTINCT FROM
               (OLD.id, OLD.tenant_id, OLD.source_document_uuid, OLD.source_content_sha256,
                OLD.source_provenance, OLD.created_by, OLD.created_at) THEN
                RAISE EXCEPTION
                    'Assessment Result import provenance and creation facts are immutable'
                    USING ERRCODE = 'check_violation',
                          CONSTRAINT = 'trg_assessment_result_origin_immutable';
            END IF;
            RETURN NEW;
        END;
    """,
}


def upgrade() -> None:
    connection = op.get_bind()
    connection.execute(
        sa.text(f"LOCK TABLE {', '.join(LOCKED_TABLES)} IN SHARE ROW EXCLUSIVE MODE")
    )
    preflight(connection)

    allowed = ", ".join(f"'{value}'" for value in ASSESSMENT_TYPES)
    for table, check_name in TYPE_CHECKS:
        # Fast default: catalog-only classification of existing rows; no row rewrite and no
        # row trigger. The default is dropped at once, so no later insert inherits it.
        op.add_column(
            table,
            sa.Column(
                "assessment_type",
                sa.String(length=32),
                nullable=False,
                server_default=sa.text(f"'{LEGACY_ASSESSMENT_TYPE}'"),
            ),
        )
        op.alter_column(table, "assessment_type", server_default=None)
        op.create_check_constraint(check_name, table, f"assessment_type IN ({allowed})")

    for table, name, columns in NEW_UNIQUE_KEYS:
        op.create_unique_constraint(name, table, list(columns))
    for table, name, columns, referenced, referenced_columns in NEW_FOREIGN_KEYS:
        op.create_foreign_key(
            name, table, referenced, list(columns), list(referenced_columns), ondelete="RESTRICT"
        )

    for function, body in _TRIGGER_FUNCTIONS.items():
        op.execute(
            f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql "
            f"SET search_path = pg_catalog, pg_temp AS $fn${body}$fn$"
        )
    for table, trigger, function, timing in NEW_TRIGGERS:
        op.execute(
            f"CREATE TRIGGER {trigger} {timing} ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )


def downgrade() -> None:
    connection = op.get_bind()
    classified = connection.execute(
        sa.text("SELECT count(*) FROM assessment_plans WHERE assessment_type <> :legacy"),
        {"legacy": LEGACY_ASSESSMENT_TYPE},
    ).scalar_one()
    if classified:
        raise RelationalIntegrityPreflightError(
            f"Refusing to drop assessment classification: {classified} Assessment Plan(s) are "
            "classified other than 'legacy_unclassified'."
        )
    for table, trigger, _, _ in reversed(NEW_TRIGGERS):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
    for function in reversed(list(_TRIGGER_FUNCTIONS)):
        op.execute(f"DROP FUNCTION {function}()")
    for table, name, *_ in reversed(NEW_FOREIGN_KEYS):
        op.drop_constraint(name, table, type_="foreignkey")
    for table, name, _ in reversed(NEW_UNIQUE_KEYS):
        op.drop_constraint(name, table, type_="unique")
    for table, check_name in reversed(TYPE_CHECKS):
        op.drop_constraint(check_name, table, type_="check")
        op.drop_column(table, "assessment_type")
