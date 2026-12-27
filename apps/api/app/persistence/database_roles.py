# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""PostgreSQL role, ownership and privilege foundation (ADR 0029 §8, milestone 29.1a).

Two separate operator steps:

* ``bootstrap-roles`` is cluster-level. It requires a PostgreSQL superuser connection,
  creates or normalizes the three login roles inside one transaction, removes role
  memberships held by them, resets their role-specific settings and makes ``oscal_owner``
  the owner of the database and its ``public`` schema. It refuses (without changes) when
  application objects are owned by another role or when other roles can assume an
  application role. It never transfers ownership of existing application objects; that
  belongs to the coordinated installation (ADR 0029 §13).
* ``apply-privileges`` is database-level. It runs as ``oscal_owner`` after Alembic
  migrations inside one transaction. It verifies the role isolation contract, ownership,
  the explicit table and column classification below and the absence of ACL entries for
  unexpected roles; then it re-establishes the database, schema, table, column, sequence,
  routine and (global and schema-specific) default ACLs and verifies the resulting ACLs
  exactly. Any violation raises and the caller's transaction rolls back.

This module grants nothing by default. A table that is not classified in
``RUNTIME_TABLE_ACCESS`` makes ``apply-privileges`` fail, and every column of a table with
column-level UPDATE privileges must be classified explicitly as updatable, lock-only or
protected, so a new column never becomes writable without deliberate review.
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DisconnectionError, SQLAlchemyError
from sqlalchemy.pool import NullPool

logger = logging.getLogger(__name__)

OWNER_ROLE = "oscal_owner"
RUNTIME_ROLE = "oscal_runtime"
PROVISIONER_ROLE = "oscal_provisioner"
BUSINESS_ROLES = (RUNTIME_ROLE, PROVISIONER_ROLE)
ALL_ROLES = (OWNER_ROLE, RUNTIME_ROLE, PROVISIONER_ROLE)
TRUSTED_SCHEMA = "public"
MIGRATION_DATABASE_URL_VARIABLE = "MIGRATION_DATABASE_URL"
MINIMUM_PASSWORD_LENGTH = 16
PUBLIC_GRANTEE = "PUBLIC"
PASSWORD_VERIFIER_ALGORITHM = "scram-sha-256"
BOOTSTRAP_LOCK_TIMEOUT = "10s"
BOOTSTRAP_CONNECT_TIMEOUT_SECONDS = 10

# PostgreSQL 17 table privileges (MAINTAIN was added in PostgreSQL 17).
TABLE_PRIVILEGE_NAMES = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
    "MAINTAIN",
)


class DatabaseRoleError(RuntimeError):
    """Raised when a connection, role or privilege state violates the role contract."""


class TableClass(StrEnum):
    MIGRATION = "migration"
    ADMINISTRATIVE = "administrative"
    IDENTITY = "identity"
    SEED_MARKER = "seed_marker"
    WORKING = "working"
    IMMUTABLE = "immutable"
    JOURNAL = "journal"


@dataclass(frozen=True)
class RuntimeTableAccess:
    """Explicit runtime privileges for one table.

    ``privileges`` are table-level and never include UPDATE: UPDATE is granted only per
    column through ``update_columns`` (explicit allowlist of business-mutable and
    bookkeeping columns) and ``transitional_lock_columns``.

    ``transitional_lock_columns`` would receive UPDATE only because code or triggers take row
    locks (``FOR UPDATE``/``FOR SHARE``) on rows the runtime never updates (PostgreSQL
    requires UPDATE on a column for any row lock). Milestone 29.1b removed every such use
    (TB-ADR29-02); no table may declare them without a new, documented debt decision
    (asserted by ``tests/test_database_roles_contract.py``).

    ``protected_columns`` lists every remaining column of a table that has any column-level
    UPDATE privilege. ``apply_privileges`` fails if the actual columns differ from
    ``update_columns + transitional_lock_columns + protected_columns``. Column-level ACLs
    complement, and do not replace, the relational invariants of ADR 0029 §9 (for example
    write-once implementation binding, enforced by database triggers since 29.1c2).
    """

    classification: TableClass
    privileges: frozenset[str] = frozenset()
    insert_columns: tuple[str, ...] = ()
    update_columns: tuple[str, ...] = ()
    transitional_lock_columns: tuple[str, ...] = ()
    protected_columns: tuple[str, ...] = ()
    note: str = field(default="", compare=False)

    @property
    def runtime_update_columns(self) -> tuple[str, ...]:
        return self.update_columns + self.transitional_lock_columns

    @property
    def requires_column_classification(self) -> bool:
        return bool(self.runtime_update_columns)


_SELECT = frozenset({"SELECT"})
_APPEND = frozenset({"SELECT", "INSERT"})
_APPEND_DELETE = frozenset({"SELECT", "INSERT", "DELETE"})

# Bookkeeping columns written on every aggregate update (ADR 0022 optimistic concurrency).
_AUDITED_BOOKKEEPING = ("updated_by", "updated_at", "concurrency_version")

RUNTIME_TABLE_ACCESS: Mapping[str, RuntimeTableAccess] = {
    "alembic_version": RuntimeTableAccess(TableClass.MIGRATION, note="Owner-only migration state."),
    "tenants": RuntimeTableAccess(
        TableClass.ADMINISTRATIVE, _SELECT, note="Created by owner-run administrative bootstrap."
    ),
    "tenant_memberships": RuntimeTableAccess(
        TableClass.ADMINISTRATIVE, _SELECT, note="Membership administration is not a runtime write."
    ),
    "organizations": RuntimeTableAccess(
        TableClass.ADMINISTRATIVE, _SELECT, note="No supported runtime entry point creates them."
    ),
    "user_identities": RuntimeTableAccess(
        TableClass.IDENTITY,
        _SELECT,
        insert_columns=(
            "id",
            "issuer",
            "subject",
            "display_name",
            "email",
            "created_at",
            "updated_at",
        ),
        update_columns=("display_name", "email", "updated_at"),
        # actor_kind and identity_assurance are neither insertable nor updatable by the
        # runtime: new rows receive the database defaults human/unattested (ADR 0029 §2, §8);
        # the reserved technical issuer is therefore uninsertable for the runtime (CHECK).
        protected_columns=(
            "id",
            "issuer",
            "subject",
            "created_at",
            "actor_kind",
            "identity_assurance",
        ),
        note=(
            "Identity resolution: keys and display attributes on INSERT (classification by "
            "database default), changed display attributes on UPDATE."
        ),
    ),
    "demo_seed_runs": RuntimeTableAccess(TableClass.SEED_MARKER, _APPEND),
    "catalogs": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        note="Revision allocation is serialized by the installation gate; no row lock.",
    ),
    "catalog_revisions": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        note=(
            "Not row-locked by the runtime: services rely on the installation gate; the "
            "revision-lock triggers run with owner rights (SECURITY DEFINER)."
        ),
    ),
    "catalog_group_indexes": RuntimeTableAccess(TableClass.WORKING, _APPEND),
    "catalog_control_indexes": RuntimeTableAccess(TableClass.WORKING, _APPEND),
    "profiles": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=("title", "document", "updated_at", "concurrency_version"),
        protected_columns=("id", "tenant_id", "created_at"),
        note="SQLProfileRepository.update and mapper version bumps.",
    ),
    "profile_imports": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=("position", "active"),
        protected_columns=("id", "tenant_id", "profile_id", "catalog_id", "revision_id"),
        note="Import reordering/deactivation; identity and source are trigger-protected too.",
    ),
    "mapping_collections": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND_DELETE,
        update_columns=("document", *_AUDITED_BOOKKEEPING),
        protected_columns=("id", "tenant_id", "created_by", "created_at"),
        note="SQLMappingRepository.update; supported delete.",
    ),
    "mapping_members": RuntimeTableAccess(TableClass.WORKING, _APPEND_DELETE),
    "control_implementations": RuntimeTableAccess(
        TableClass.WORKING,
        _SELECT,
        # ADR 0029 §7/§8 (29.1c4a): no table-wide INSERT, so the database-controlled
        # provenance_complete classification can never be supplied by the runtime.
        # PO decision B (29.1c4a, migration c6d4a8e2f0b1): system_id and system_component_id
        # are not insertable either — every implementation is created unbound and bound later
        # by the write-once NULL->value UPDATE below. Trigger trg_implementation_created_unbound
        # additionally rejects a bound INSERT for every role (defence in depth).
        insert_columns=(
            "id",
            "tenant_id",
            "organization_id",
            "profile_id",
            "profile_import_id",
            "catalog_id",
            "revision_id",
            "oscal_control_id",
            "description",
            "status",
            "oscal_implementation_status",
            "oscal_status_explanation",
            "evidence_references",
            "created_by",
            "updated_by",
            "created_at",
            "updated_at",
            "concurrency_version",
        ),
        update_columns=(
            "description",
            "status",
            "evidence_references",
            "oscal_implementation_status",
            "oscal_status_explanation",
            # NULL->value System/component binding on SSP association. Write-once
            # (no substitution, no clearing) is enforced for every role by the trigger
            # trg_implementation_binding_write_once (ADR 0029 §9.5, migration d9e2a6b4c1f8).
            "system_id",
            "system_component_id",
            *_AUDITED_BOOKKEEPING,
        ),
        protected_columns=(
            "id",
            "tenant_id",
            "organization_id",
            "profile_id",
            "profile_import_id",
            "catalog_id",
            "revision_id",
            "oscal_control_id",
            "created_by",
            "created_at",
            # Database-supplied (false before activation) and immutable for every role
            # (trigger trg_implementation_provenance, ADR 0029 §7, milestone 29.1c4a).
            "provenance_complete",
        ),
        note="ImplementationService.create/update and SSP association binding.",
    ),
    "implementation_responsibilities": RuntimeTableAccess(
        TableClass.WORKING,
        _SELECT,
        # ADR 0029 §6 D1/§9.8 (29.1c3): new assignments insert identity columns only; the
        # database supplies decision_state (pending for named assignments before Package 2).
        # No DELETE: removal is the terminal tombstone removed_at (NULL -> now() once).
        insert_columns=("id", "tenant_id", "implementation_id", "kind", "user_id", "role"),
        update_columns=("removed_at",),
        protected_columns=(
            "id",
            "tenant_id",
            "implementation_id",
            "kind",
            "user_id",
            "role",
            "decision_state",
        ),
        note="ImplementationService assignment diff: insert added, tombstone removed.",
    ),
    "component_definitions": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND_DELETE,
        update_columns=("document", *_AUDITED_BOOKKEEPING),
        protected_columns=("id", "tenant_id", "created_by", "created_at"),
        note="ComponentDefinitionService.update/delete_component; supported delete.",
    ),
    "component_definition_components": RuntimeTableAccess(TableClass.WORKING, _APPEND_DELETE),
    "component_definition_sources": RuntimeTableAccess(TableClass.WORKING, _APPEND_DELETE),
    "component_definition_snapshots": RuntimeTableAccess(TableClass.IMMUTABLE, _APPEND),
    "information_systems": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=(
            "name",
            "description",
            "system_boundary",
            "system_ids",
            "information_types",
            "operational_status",
            "status_remarks",
            "security_sensitivity_level",
            *_AUDITED_BOOKKEEPING,
        ),
        protected_columns=("id", "tenant_id", "organization_id", "created_by", "created_at"),
        note="SystemSecurityPlanService.update_system and token bumps.",
    ),
    "system_components": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=("component", *_AUDITED_BOOKKEEPING),
        protected_columns=(
            "id",
            "tenant_id",
            "system_id",
            "oscal_component_uuid",
            "source_snapshot_id",
            "source_component_uuid",
            "is_system_component",
            "created_by",
            "created_at",
        ),
        note="SystemSecurityPlanService.update_component and token bumps.",
    ),
    "system_security_plans": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=("title", "control_implementation_description", *_AUDITED_BOOKKEEPING),
        protected_columns=(
            "id",
            "tenant_id",
            "system_id",
            "catalog_id",
            "revision_id",
            "created_by",
            "created_at",
        ),
        note="SSP update, association/publication token bumps.",
    ),
    "system_security_plan_implementations": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND_DELETE,
        note="Not row-locked: the gate and the locked SSP row serialize association writers.",
    ),
    "system_security_plan_versions": RuntimeTableAccess(TableClass.IMMUTABLE, _APPEND),
    "assessment_plans": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=("title", "description", "working_data", *_AUDITED_BOOKKEEPING),
        protected_columns=(
            "id",
            "tenant_id",
            "system_id",
            "system_security_plan_id",
            "system_security_plan_version_id",
            # ADR 0029 §4: immutable classification (also trigger-protected for every role).
            "assessment_type",
            "created_by",
            "created_at",
        ),
        note="AssessmentPlanService.update_plan and publication token bumps.",
    ),
    "assessment_plan_versions": RuntimeTableAccess(TableClass.IMMUTABLE, _APPEND),
    "assessment_results": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=("title", "description", "working_data", *_AUDITED_BOOKKEEPING),
        protected_columns=(
            "id",
            "tenant_id",
            "system_id",
            "assessment_plan_id",
            "assessment_plan_version_id",
            "source_document_uuid",
            "source_content_sha256",
            "source_provenance",
            "created_by",
            "created_at",
        ),
        note="AssessmentResultService.update_result and publication; import source immutable.",
    ),
    "assessment_result_versions": RuntimeTableAccess(TableClass.IMMUTABLE, _APPEND),
    "technical_repository_sources": RuntimeTableAccess(
        TableClass.WORKING,
        _APPEND,
        update_columns=(
            "name", "ref", "roots", "active", "version", "generation", "snapshot_id",
            "activated_at", "last_attempt",
        ),
        protected_columns=("tenant_id", "id", "locator"),
    ),
    "technical_repository_snapshots": RuntimeTableAccess(TableClass.IMMUTABLE, _APPEND),
    "technical_repository_catalogs": RuntimeTableAccess(TableClass.IMMUTABLE, _APPEND),
    # ADR 0029 §7/§8 (29.1c4a): no direct journal or head access for any business role.
    # Heads are initialized by the owner-defined trigger trg_system_journal_head_initialize
    # (SECURITY DEFINER); no writer appends events before the coordinated activation.
    "system_journal_heads": RuntimeTableAccess(
        TableClass.JOURNAL, note="Owner-only; initialized by database trigger."
    ),
    "participation_events": RuntimeTableAccess(
        TableClass.JOURNAL, note="Owner-only; empty and not captured before activation."
    ),
}

# Milestone 29.1a prepares only the isolated provisioner role and credential boundary.
# Grant issuance, revocation and assurance procedures (and their privileges) are later work.
PROVISIONER_TABLE_ACCESS: Mapping[str, RuntimeTableAccess] = {}


@dataclass(frozen=True)
class RolePasswords:
    owner: str = field(repr=False)
    runtime: str = field(repr=False)
    provisioner: str = field(repr=False)

    def __post_init__(self) -> None:
        values = (self.owner, self.runtime, self.provisioner)
        if any(len(value) < MINIMUM_PASSWORD_LENGTH for value in values):
            raise DatabaseRoleError(
                f"Each database role password must have at least "
                f"{MINIMUM_PASSWORD_LENGTH} characters."
            )
        if len(set(values)) != len(values):
            raise DatabaseRoleError("Database role passwords must be distinct.")

    def for_role(self, role: str) -> str:
        return {
            OWNER_ROLE: self.owner,
            RUNTIME_ROLE: self.runtime,
            PROVISIONER_ROLE: self.provisioner,
        }[role]


# --- Role isolation contract -------------------------------------------------------------

_ROLE_ARRAY = "ARRAY[" + ", ".join(f"'{role}'" for role in ALL_ROLES) + "]::name[]"
_IDENTITY_QUERY = "SELECT current_user, session_user"

# One read-only catalog query, usable by every application role (pg_roles, pg_auth_members,
# pg_db_role_setting and pg_has_role are readable by PUBLIC). No percent characters: the
# text is executed without parameters through both SQLAlchemy and raw psycopg cursors.
ROLE_CONTRACT_QUERY = f"""
WITH expected(rolname) AS (SELECT unnest({_ROLE_ARRAY})),
app AS (
    SELECT r.oid, r.rolname, r.rolsuper, r.rolinherit, r.rolcreaterole, r.rolcreatedb,
           r.rolreplication, r.rolbypassrls, r.rolcanlogin
    FROM pg_catalog.pg_roles r WHERE r.rolname = ANY ({_ROLE_ARRAY})
)
SELECT 'role ' || e.rolname || ' does not exist'
FROM expected e WHERE NOT EXISTS (SELECT 1 FROM app a WHERE a.rolname = e.rolname)
UNION ALL
SELECT 'role ' || a.rolname || ' has forbidden attribute ' || f.attribute
FROM app a CROSS JOIN LATERAL (VALUES
    ('SUPERUSER', a.rolsuper), ('CREATEROLE', a.rolcreaterole), ('CREATEDB', a.rolcreatedb),
    ('REPLICATION', a.rolreplication), ('BYPASSRLS', a.rolbypassrls),
    ('INHERIT', a.rolinherit), ('NOLOGIN', NOT a.rolcanlogin)
) AS f(attribute, present)
WHERE f.present
UNION ALL
SELECT 'role ' || pg_catalog.pg_get_userbyid(m.member) || ' is a member of role '
       || pg_catalog.pg_get_userbyid(m.roleid)
       || CASE WHEN m.admin_option THEN ' WITH ADMIN OPTION' ELSE '' END
FROM pg_catalog.pg_auth_members m
WHERE m.member IN (SELECT oid FROM app) OR m.roleid IN (SELECT oid FROM app)
UNION ALL
SELECT 'role ' || a.rolname || ' can assume role ' || r.rolname
FROM app a JOIN pg_catalog.pg_roles r ON r.oid <> a.oid
WHERE NOT a.rolsuper
  AND NOT (a.rolname = '{OWNER_ROLE}' AND r.rolname = 'pg_database_owner')
  AND (pg_catalog.pg_has_role(a.oid, r.oid, 'MEMBER')
       OR pg_catalog.pg_has_role(a.oid, r.oid, 'USAGE')
       OR pg_catalog.pg_has_role(a.oid, r.oid, 'SET'))
UNION ALL
SELECT 'role ' || a.rolname || ' has persistent role-specific settings'
       || CASE WHEN s.setdatabase = 0 THEN ''
               ELSE ' in database ' || coalesce(
                   (SELECT d.datname::text FROM pg_catalog.pg_database d
                    WHERE d.oid = s.setdatabase), s.setdatabase::text) END
FROM pg_catalog.pg_db_role_setting s JOIN app a ON a.oid = s.setrole
UNION ALL
SELECT 'database ' || d.datname || ' is not owned by {OWNER_ROLE}'
FROM pg_catalog.pg_database d
WHERE d.datname = pg_catalog.current_database()
  AND pg_catalog.pg_get_userbyid(d.datdba) <> '{OWNER_ROLE}'
"""


def _contract_error(violations: Iterable[str]) -> DatabaseRoleError:
    return DatabaseRoleError(
        "Database role isolation contract violated: "
        + "; ".join(sorted(violations))
        + ". Run bootstrap-roles (superuser) after resolving external memberships."
    )


def role_contract_violations(connection: Connection) -> list[str]:
    """Return violations of the three-role isolation contract (empty when compliant).

    Checks existence and attributes (LOGIN, NOSUPERUSER, NOCREATEROLE, NOCREATEDB,
    NOREPLICATION, NOBYPASSRLS, NOINHERIT) of all three roles, every direct membership held
    by or granted into an application role, every directly or transitively assumable role
    (``pg_has_role`` MEMBER/USAGE/SET), persistent role-specific settings and ownership of
    the connected database by ``oscal_owner``.
    """
    return sorted(connection.exec_driver_sql(ROLE_CONTRACT_QUERY).scalars())


def _check_identity(row: Any, expected_role: str) -> None:
    if row is None:
        raise DatabaseRoleError("Unable to determine the effective database role.")
    current, session = row
    if current != expected_role or session != expected_role:
        raise DatabaseRoleError(
            f"Database connection uses role {session!r}/{current!r}; expected {expected_role!r}."
        )


def assert_connection_role(connection: Connection, expected_role: str) -> None:
    """Assert session and effective role and the role isolation contract."""
    _check_identity(connection.exec_driver_sql(_IDENTITY_QUERY).one(), expected_role)
    violations = role_contract_violations(connection)
    if violations:
        raise _contract_error(violations)


def _dbapi_rows(dbapi_connection: Any, query: str) -> list[tuple[Any, ...]]:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute(query)
        rows = list(cursor.fetchall())
    finally:
        cursor.close()
        dbapi_connection.rollback()
    return rows


def _assert_dbapi_role(dbapi_connection: Any, expected_role: str) -> None:
    rows = _dbapi_rows(dbapi_connection, _IDENTITY_QUERY)
    _check_identity(rows[0] if rows else None, expected_role)
    violations = [row[0] for row in _dbapi_rows(dbapi_connection, ROLE_CONTRACT_QUERY)]
    if violations:
        raise _contract_error(violations)


def create_role_engine(url: str, expected_role: str, **engine_options: Any) -> Engine:
    """Create an engine whose connections must authenticate as ``expected_role``.

    There is no fallback: a URL for another role is rejected before connecting. Every new
    DBAPI connection verifies session and effective role and the complete role isolation
    contract (``role_contract_violations``). Every pool checkout re-verifies session and
    effective role; a mismatch invalidates the pooled connection and forces a new, fully
    validated connection. Role configuration changes made by trusted administrators after
    a connection was validated are not detected on that pooled connection: dispose the
    engine (or restart the process) after such changes.
    """
    if expected_role not in ALL_ROLES:
        raise DatabaseRoleError(f"Unknown database role {expected_role!r}.")
    parsed = make_url(url)
    if parsed.get_backend_name() != "postgresql":
        raise DatabaseRoleError("Database role engines require PostgreSQL.")
    if parsed.username != expected_role:
        raise DatabaseRoleError(
            f"Database URL for {expected_role!r} authenticates as {parsed.username!r}."
        )
    engine = create_engine(url, **engine_options)

    @event.listens_for(engine, "connect")
    def _verify_role(dbapi_connection: Any, _connection_record: Any) -> None:
        _assert_dbapi_role(dbapi_connection, expected_role)

    @event.listens_for(engine, "checkout")
    def _verify_identity(dbapi_connection: Any, _record: Any, _proxy: Any) -> None:
        try:
            rows = _dbapi_rows(dbapi_connection, _IDENTITY_QUERY)
        except Exception as error:  # noqa: BLE001 - any failure invalidates the connection
            raise DisconnectionError("Pooled connection failed identity verification.") from error
        if not rows or tuple(rows[0]) != (expected_role, expected_role):
            logger.warning("database_role_identity_mismatch_on_checkout expected=%s", expected_role)
            raise DisconnectionError("Pooled connection no longer uses the expected role.")

    return engine


def _quote(connection: Connection, identifier: str) -> str:
    return connection.dialect.identifier_preparer.quote_identifier(identifier)


# --- Ownership -------------------------------------------------------------------------------

_FOREIGN_OWNED_OBJECTS_QUERY = """
SELECT o.kind || ' ' || o.name || ' (owner ' || pg_catalog.pg_get_userbyid(o.owner) || ')'
FROM (
    SELECT 'relation' AS kind, c.relname::text AS name, c.relowner AS owner, c.relnamespace AS ns
    FROM pg_catalog.pg_class c
    UNION ALL SELECT 'routine', p.oid::regprocedure::text, p.proowner, p.pronamespace
    FROM pg_catalog.pg_proc p
    UNION ALL SELECT 'type', t.typname::text, t.typowner, t.typnamespace FROM pg_catalog.pg_type t
    UNION ALL SELECT 'operator', o.oid::regoperator::text, o.oprowner, o.oprnamespace
    FROM pg_catalog.pg_operator o
    UNION ALL SELECT 'collation', c.collname::text, c.collowner, c.collnamespace
    FROM pg_catalog.pg_collation c
    UNION ALL SELECT 'conversion', c.conname::text, c.conowner, c.connamespace
    FROM pg_catalog.pg_conversion c
    UNION ALL SELECT 'operator class', c.opcname::text, c.opcowner, c.opcnamespace
    FROM pg_catalog.pg_opclass c
    UNION ALL SELECT 'operator family', f.opfname::text, f.opfowner, f.opfnamespace
    FROM pg_catalog.pg_opfamily f
    UNION ALL SELECT 'text search configuration', c.cfgname::text, c.cfgowner, c.cfgnamespace
    FROM pg_catalog.pg_ts_config c
    UNION ALL SELECT 'text search dictionary', d.dictname::text, d.dictowner, d.dictnamespace
    FROM pg_catalog.pg_ts_dict d
    UNION ALL SELECT 'statistics object', s.stxname::text, s.stxowner, s.stxnamespace
    FROM pg_catalog.pg_statistic_ext s
    UNION ALL SELECT 'extension', e.extname::text, e.extowner, e.extnamespace
    FROM pg_catalog.pg_extension e
) o
WHERE o.ns = pg_catalog.to_regnamespace(:schema)
  AND pg_catalog.pg_get_userbyid(o.owner) <> :owner
ORDER BY 1
"""


def foreign_owned_objects(connection: Connection) -> list[str]:
    """Objects in the trusted schema (any supported kind) not owned by ``oscal_owner``."""
    return list(
        connection.execute(
            text(_FOREIGN_OWNED_OBJECTS_QUERY), {"schema": TRUSTED_SCHEMA, "owner": OWNER_ROLE}
        ).scalars()
    )


def _ownership_violations(connection: Connection) -> list[str]:
    rows = connection.execute(
        text(
            "SELECT 'database ' || d.datname FROM pg_catalog.pg_database d "
            "WHERE d.datname = current_database() "
            "AND pg_catalog.pg_get_userbyid(d.datdba) <> :owner "
            "UNION ALL SELECT 'schema ' || n.nspname FROM pg_catalog.pg_namespace n "
            "WHERE n.nspname = :schema AND pg_catalog.pg_get_userbyid(n.nspowner) <> :owner"
        ),
        {"schema": TRUSTED_SCHEMA, "owner": OWNER_ROLE},
    ).scalars()
    return sorted([*rows, *foreign_owned_objects(connection)])


# --- Bootstrap -------------------------------------------------------------------------------


def _bootstrap_blockers(connection: Connection) -> list[str]:
    """Memberships whose removal would change another role's access: refused, not fixed."""
    return list(
        connection.execute(
            text(
                "SELECT 'role ' || m.rolname || ' is a member of application role ' "
                "|| g.rolname || ' (granted by ' || gr.rolname || ')' "
                "FROM pg_catalog.pg_auth_members a "
                "JOIN pg_catalog.pg_roles g ON g.oid = a.roleid "
                "JOIN pg_catalog.pg_roles m ON m.oid = a.member "
                "JOIN pg_catalog.pg_roles gr ON gr.oid = a.grantor "
                "WHERE g.rolname = ANY(:roles) AND NOT m.rolname = ANY(:roles) "
                "UNION ALL "
                "SELECT 'application role ' || gr.rolname || ' granted role ' || g.rolname "
                "|| ' to role ' || m.rolname "
                "FROM pg_catalog.pg_auth_members a "
                "JOIN pg_catalog.pg_roles g ON g.oid = a.roleid "
                "JOIN pg_catalog.pg_roles m ON m.oid = a.member "
                "JOIN pg_catalog.pg_roles gr ON gr.oid = a.grantor "
                "WHERE gr.rolname = ANY(:roles) AND NOT m.rolname = ANY(:roles) "
                "ORDER BY 1"
            ),
            {"roles": list(ALL_ROLES)},
        ).scalars()
    )


def role_password_statement(raw_connection: Any, role: str, password: str, *, exists: bool) -> Any:
    """Build CREATE/ALTER ROLE with a client-side SCRAM-SHA-256 verifier.

    ``PQencryptPasswordConn`` (libpq, exposed by psycopg as ``PGconn.encrypt_password``)
    computes the verifier locally, so the plaintext password is never transmitted or placed
    in an SQL statement. The verifier is still sensitive (offline guessing): never log it.
    """
    from psycopg import sql

    verifier = raw_connection.pgconn.encrypt_password(
        password.encode("utf-8"),
        role.encode("utf-8"),
        PASSWORD_VERIFIER_ALGORITHM.encode("ascii"),
    ).decode("ascii")
    if not verifier.startswith("SCRAM-SHA-256$"):
        raise DatabaseRoleError("libpq did not produce a SCRAM-SHA-256 password verifier.")
    return sql.SQL(
        "{} ROLE {} WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT "
        "NOREPLICATION NOBYPASSRLS PASSWORD {}"
    ).format(
        sql.SQL("ALTER" if exists else "CREATE"),
        sql.Identifier(role),
        sql.Literal(verifier),
    )


def bootstrap_roles(admin_url: str, passwords: RolePasswords) -> None:
    """Cluster-level bootstrap in one transaction. Requires a separate superuser connection.

    Refuses without changes when the trusted schema contains objects not owned by
    ``oscal_owner`` or when a non-application role is a member of (or was granted a role by)
    an application role. Normalizes role attributes and passwords (SCRAM verifiers), revokes
    memberships held by application roles, resets their role-specific settings and sets
    database and schema ownership, then verifies the role isolation contract. Any failure
    rolls back every change.
    """
    import psycopg

    database = make_url(admin_url).database
    if not database:
        raise DatabaseRoleError("The administrative URL must name the target database.")
    engine = create_engine(
        admin_url,
        poolclass=NullPool,
        connect_args={"connect_timeout": BOOTSTRAP_CONNECT_TIMEOUT_SECONDS},
    )
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql(f"SET LOCAL lock_timeout = '{BOOTSTRAP_LOCK_TIMEOUT}'")
            current, superuser = connection.exec_driver_sql(
                "SELECT current_user, rolsuper FROM pg_catalog.pg_roles "
                "WHERE rolname = current_user"
            ).one()
            if not superuser or current in ALL_ROLES:
                raise DatabaseRoleError(
                    "Cluster role bootstrap requires a separate PostgreSQL superuser connection."
                )
            foreign_objects = foreign_owned_objects(connection)
            if foreign_objects:
                raise DatabaseRoleError(
                    f"Schema {TRUSTED_SCHEMA!r} contains objects not owned by {OWNER_ROLE!r}: "
                    f"{', '.join(foreign_objects)}. Ownership transfer is part of the "
                    "coordinated installation (ADR 0029 §13) and is not performed by this "
                    "bootstrap."
                )
            blockers = _bootstrap_blockers(connection)
            if blockers:
                raise DatabaseRoleError(
                    "Unexpected role memberships involve application roles: "
                    f"{'; '.join(blockers)}. Resolving them would change another role's "
                    "access; review and revoke them manually (for example REVOKE "
                    "<application role> FROM <role>), then rerun bootstrap-roles."
                )
            raw = connection.connection.driver_connection
            if raw is None:
                raise DatabaseRoleError("The administrative connection is not available.")
            for role in ALL_ROLES:
                exists = connection.execute(
                    text("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :role"),
                    {"role": role},
                ).scalar()
                statement = role_password_statement(
                    raw, role, passwords.for_role(role), exists=bool(exists)
                )
                try:
                    with raw.cursor() as cursor:
                        cursor.execute(statement)
                except psycopg.Error as error:
                    # Never chain the original error: keep statement text out of reports.
                    raise DatabaseRoleError(
                        f"Could not create or normalize role {role!r} (SQLSTATE {error.sqlstate})."
                    ) from None
            memberships = connection.execute(
                text(
                    "SELECT g.rolname, m.rolname, gr.rolname FROM pg_catalog.pg_auth_members a "
                    "JOIN pg_catalog.pg_roles g ON g.oid = a.roleid "
                    "JOIN pg_catalog.pg_roles m ON m.oid = a.member "
                    "JOIN pg_catalog.pg_roles gr ON gr.oid = a.grantor "
                    "WHERE m.rolname = ANY(:roles) ORDER BY 1, 2, 3"
                ),
                {"roles": list(ALL_ROLES)},
            ).all()
            for granted, member, grantor in memberships:
                connection.exec_driver_sql(
                    f"REVOKE {_quote(connection, granted)} FROM {_quote(connection, member)} "
                    f"GRANTED BY {_quote(connection, grantor)} CASCADE"
                )
            settings = connection.execute(
                text(
                    "SELECT r.rolname, d.datname FROM pg_catalog.pg_db_role_setting s "
                    "JOIN pg_catalog.pg_roles r ON r.oid = s.setrole "
                    "LEFT JOIN pg_catalog.pg_database d ON d.oid = s.setdatabase "
                    "WHERE r.rolname = ANY(:roles) ORDER BY 1, 2"
                ),
                {"roles": list(ALL_ROLES)},
            ).all()
            for role, setting_database in settings:
                scope = (
                    f" IN DATABASE {_quote(connection, setting_database)}"
                    if setting_database
                    else ""
                )
                connection.exec_driver_sql(
                    f"ALTER ROLE {_quote(connection, role)}{scope} RESET ALL"
                )
            connection.exec_driver_sql(
                f"ALTER DATABASE {_quote(connection, database)} OWNER TO {OWNER_ROLE}"
            )
            connection.exec_driver_sql(f"ALTER SCHEMA {TRUSTED_SCHEMA} OWNER TO {OWNER_ROLE}")
            violations = role_contract_violations(connection)
            if violations:
                raise _contract_error(violations)
    finally:
        engine.dispose()
    logger.info("database_roles_bootstrapped database=%s", database)


# --- Privileges ------------------------------------------------------------------------------


def _schema_objects(connection: Connection) -> tuple[set[str], list[str]]:
    rows = connection.execute(
        text(
            "SELECT c.relname, c.relkind FROM pg_catalog.pg_class c "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relkind NOT IN ('i', 'I', 't', 'c')"
        ),
        {"schema": TRUSTED_SCHEMA},
    ).all()
    tables = {name for name, kind in rows if kind in ("r", "p")}
    unsupported = sorted(f"{name} ({kind})" for name, kind in rows if kind not in ("r", "p"))
    return tables, unsupported


def _table_columns(connection: Connection) -> dict[str, list[str]]:
    rows = connection.execute(
        text(
            "SELECT c.relname, a.attname FROM pg_catalog.pg_attribute a "
            "JOIN pg_catalog.pg_class c ON c.oid = a.attrelid "
            "JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :schema AND c.relkind IN ('r', 'p') "
            "AND a.attnum > 0 AND NOT a.attisdropped ORDER BY c.relname, a.attnum"
        ),
        {"schema": TRUSTED_SCHEMA},
    ).all()
    columns: dict[str, list[str]] = {}
    for table, column in rows:
        columns.setdefault(table, []).append(column)
    return columns


def column_classification_violations(
    manifest: Mapping[str, RuntimeTableAccess], columns: Mapping[str, Iterable[str]]
) -> list[str]:
    """Columns of UPDATE-capable tables that are unclassified, stale or doubly classified."""
    violations: list[str] = []
    for table, access in sorted(manifest.items()):
        actual = set(columns.get(table, ()))
        referenced = set(access.insert_columns) | set(access.runtime_update_columns)
        stale = sorted(referenced - actual)
        if stale:
            violations.append(f"{table}: privileges reference missing columns {stale}")
        if not access.requires_column_classification:
            if access.protected_columns:
                violations.append(f"{table}: protected columns without UPDATE privileges")
            continue
        groups = (access.update_columns, access.transitional_lock_columns, access.protected_columns)
        listed = [column for group in groups for column in group]
        duplicates = sorted({column for column in listed if listed.count(column) > 1})
        if duplicates:
            violations.append(f"{table}: columns classified more than once {duplicates}")
        unclassified = sorted(actual - set(listed))
        missing = sorted(set(listed) - actual)
        if unclassified:
            violations.append(f"{table}: unclassified columns {unclassified}")
        if missing:
            violations.append(f"{table}: classified columns do not exist {missing}")
    return violations


_ACL_ENTRIES_QUERY = """
WITH s AS (SELECT oid FROM pg_catalog.pg_namespace WHERE nspname = :schema),
entries AS (
    SELECT 'database' AS kind, d.datname::text AS object, e.grantor, e.grantee,
           e.privilege_type, e.is_grantable
    FROM pg_catalog.pg_database d,
         pg_catalog.aclexplode(coalesce(d.datacl, pg_catalog.acldefault('d', d.datdba))) e
    WHERE d.datname = pg_catalog.current_database()
    UNION ALL
    SELECT 'schema', n.nspname::text, e.*
    FROM pg_catalog.pg_namespace n JOIN s ON s.oid = n.oid,
         pg_catalog.aclexplode(coalesce(n.nspacl, pg_catalog.acldefault('n', n.nspowner))) e
    UNION ALL
    SELECT 'relation', c.relname::text, e.*
    FROM pg_catalog.pg_class c JOIN s ON s.oid = c.relnamespace,
         pg_catalog.aclexplode(coalesce(c.relacl, pg_catalog.acldefault(
             (CASE WHEN c.relkind = 'S' THEN 's' ELSE 'r' END)::"char", c.relowner))) e
    WHERE c.relkind NOT IN ('i', 'I', 't', 'c')
    UNION ALL
    SELECT 'column', c.relname || '.' || a.attname, e.*
    FROM pg_catalog.pg_attribute a
         JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
         JOIN s ON s.oid = c.relnamespace,
         pg_catalog.aclexplode(a.attacl) e
    WHERE a.attnum > 0 AND NOT a.attisdropped AND a.attacl IS NOT NULL
    UNION ALL
    SELECT 'routine', p.oid::regprocedure::text, e.*
    FROM pg_catalog.pg_proc p JOIN s ON s.oid = p.pronamespace,
         pg_catalog.aclexplode(coalesce(p.proacl, pg_catalog.acldefault('f', p.proowner))) e
    UNION ALL
    SELECT 'type', t.typname::text, e.*
    FROM pg_catalog.pg_type t JOIN s ON s.oid = t.typnamespace,
         pg_catalog.aclexplode(coalesce(t.typacl, pg_catalog.acldefault('T', t.typowner))) e
    UNION ALL
    SELECT 'default ' || da.defaclobjtype::text
           || CASE WHEN da.defaclnamespace = 0 THEN ' global' ELSE ' schema' END,
           pg_catalog.pg_get_userbyid(da.defaclrole)::text, e.*
    FROM pg_catalog.pg_default_acl da, pg_catalog.aclexplode(da.defaclacl) e
    WHERE da.defaclrole = pg_catalog.to_regrole(:owner)
      AND (da.defaclnamespace = 0 OR da.defaclnamespace = (SELECT oid FROM s))
)
SELECT kind, object,
       CASE WHEN grantee = 0 THEN 'PUBLIC' ELSE pg_catalog.pg_get_userbyid(grantee) END,
       pg_catalog.pg_get_userbyid(grantor),
       privilege_type, is_grantable
FROM entries
"""

AclEntry = tuple[str, str, str, str, str, bool]


def acl_entries(connection: Connection) -> set[AclEntry]:
    """Explicit and default ACL entries of the application database and trusted schema.

    Each entry is ``(kind, object, grantee, grantor, privilege, grantable)``. ``NULL`` ACLs
    are expanded with ``acldefault``; ``default`` kinds are ``oscal_owner``'s global and
    trusted-schema default privileges.
    """
    rows = connection.execute(
        text(_ACL_ENTRIES_QUERY), {"schema": TRUSTED_SCHEMA, "owner": OWNER_ROLE}
    ).all()
    return {(r[0], r[1], r[2], r[3], r[4], bool(r[5])) for r in rows}


_NORMALIZABLE_GRANTEES = frozenset({PUBLIC_GRANTEE, *BUSINESS_ROLES})
_KNOWN_GRANTORS = frozenset(ALL_ROLES)


def _is_owner_entry(entry: AclEntry) -> bool:
    return entry[2] == OWNER_ROLE and entry[3] == OWNER_ROLE


def _is_public_type_usage(entry: AclEntry) -> bool:
    # PostgreSQL's built-in default: PUBLIC may USAGE types (row/array types of tables).
    kind, _, grantee, grantor, privilege, grantable = entry
    return (
        kind in ("type", "default T global", "default T schema")
        and grantee == PUBLIC_GRANTEE
        and grantor == OWNER_ROLE
        and privilege == "USAGE"
        and not grantable
    )


def unexpected_external_acl_entries(entries: Iterable[AclEntry]) -> list[str]:
    """ACL entries that ``apply_privileges`` must not silently accept or revoke."""
    violations = []
    for entry in sorted(entries):
        kind, obj, grantee, grantor, privilege, grantable = entry
        if _is_owner_entry(entry) or _is_public_type_usage(entry):
            continue
        normalizable = grantee in _NORMALIZABLE_GRANTEES and grantor in _KNOWN_GRANTORS
        if normalizable and kind != "type":
            continue
        option = " WITH GRANT OPTION" if grantable else ""
        violations.append(f"{kind} {obj}: {privilege}{option} to {grantee} by {grantor}")
    return violations


def expected_acl_entries(database: str) -> set[AclEntry]:
    """Non-owner ACL entries that must exist after ``apply_privileges``."""
    expected: set[AclEntry] = set()
    for role in BUSINESS_ROLES:
        expected.add(("database", database, role, OWNER_ROLE, "CONNECT", False))
        expected.add(("schema", TRUSTED_SCHEMA, role, OWNER_ROLE, "USAGE", False))
    manifests = ((RUNTIME_ROLE, RUNTIME_TABLE_ACCESS), (PROVISIONER_ROLE, PROVISIONER_TABLE_ACCESS))
    for role, manifest in manifests:
        for table, access in manifest.items():
            for privilege in access.privileges:
                expected.add(("relation", table, role, OWNER_ROLE, privilege, False))
            for column in access.insert_columns:
                expected.add(("column", f"{table}.{column}", role, OWNER_ROLE, "INSERT", False))
            for column in access.runtime_update_columns:
                expected.add(("column", f"{table}.{column}", role, OWNER_ROLE, "UPDATE", False))
    return expected


def acl_postcondition_violations(connection: Connection, database: str) -> list[str]:
    """Compare actual non-owner ACL entries with the exact expected contract."""
    entries = acl_entries(connection)
    actual = {e for e in entries if not (_is_owner_entry(e) or _is_public_type_usage(e))}
    expected = expected_acl_entries(database)
    violations = [
        f"unexpected {e[0]} {e[1]}: {e[4]}{' WITH GRANT OPTION' if e[5] else ''} to {e[2]}"
        for e in sorted(actual - expected)
    ]
    violations += [f"missing {e[0]} {e[1]}: {e[4]} to {e[2]}" for e in sorted(expected - actual)]
    if not any(e[0] == "default f global" for e in entries):
        violations.append("global default privileges grant EXECUTE on new routines to PUBLIC")
    return violations


def apply_privileges(connection: Connection) -> None:
    """Re-establish all ACLs. Run as ``oscal_owner`` inside one transaction.

    Raises ``DatabaseRoleError`` (leaving the caller to roll back) for any violation of the
    role isolation contract, ownership, table/column classification, ACL entries for
    unexpected roles, or a mismatch between the resulting and the expected ACLs.
    """
    assert_connection_role(connection, OWNER_ROLE)
    violations = _ownership_violations(connection)
    if violations:
        raise DatabaseRoleError(f"Objects not owned by {OWNER_ROLE!r}: {', '.join(violations)}.")
    tables, unsupported = _schema_objects(connection)
    if unsupported:
        raise DatabaseRoleError(
            f"Unclassified non-table objects in {TRUSTED_SCHEMA!r}: {', '.join(unsupported)}."
        )
    unclassified = sorted(tables - set(RUNTIME_TABLE_ACCESS))
    missing = sorted(set(RUNTIME_TABLE_ACCESS) - tables)
    if unclassified or missing:
        raise DatabaseRoleError(
            f"Table privilege classification mismatch; unclassified={unclassified}, "
            f"missing={missing}."
        )
    for manifest in (RUNTIME_TABLE_ACCESS, PROVISIONER_TABLE_ACCESS):
        wide_update = sorted(
            name for name, access in manifest.items() if "UPDATE" in access.privileges
        )
        if wide_update:
            raise DatabaseRoleError(f"Table-wide UPDATE is not permitted: {wide_update}.")
    columns = _table_columns(connection)
    column_violations = column_classification_violations(
        RUNTIME_TABLE_ACCESS, columns
    ) + column_classification_violations(PROVISIONER_TABLE_ACCESS, columns)
    if column_violations:
        raise DatabaseRoleError(
            f"Column privilege classification mismatch: {'; '.join(column_violations)}."
        )
    external = unexpected_external_acl_entries(acl_entries(connection))
    if external:
        raise DatabaseRoleError(
            "ACL entries for unexpected roles or grantors exist and were not changed: "
            f"{'; '.join(external)}. Review and revoke them explicitly, then rerun."
        )

    database_name = connection.exec_driver_sql("SELECT current_database()").scalar_one()
    database = _quote(connection, database_name)
    business = ", ".join(BUSINESS_ROLES)
    revokees = f"{PUBLIC_GRANTEE}, {business}"
    default_for = f"ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER_ROLE}"
    in_schema = f"{default_for} IN SCHEMA {TRUSTED_SCHEMA}"
    statements = [
        f"REVOKE ALL ON DATABASE {database} FROM {revokees} CASCADE",
        f"GRANT CONNECT ON DATABASE {database} TO {business}",
        f"REVOKE ALL ON SCHEMA {TRUSTED_SCHEMA} FROM {revokees} CASCADE",
        f"GRANT USAGE ON SCHEMA {TRUSTED_SCHEMA} TO {business}",
        f"REVOKE ALL ON ALL TABLES IN SCHEMA {TRUSTED_SCHEMA} FROM {revokees} CASCADE",
        f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA {TRUSTED_SCHEMA} FROM {revokees} CASCADE",
        f"REVOKE ALL ON ALL ROUTINES IN SCHEMA {TRUSTED_SCHEMA} FROM {revokees} CASCADE",
        # Global defaults: a schema-level REVOKE cannot remove a global default grant.
        f"{default_for} REVOKE ALL ON TABLES FROM {revokees}",
        f"{default_for} REVOKE ALL ON SEQUENCES FROM {revokees}",
        f"{default_for} REVOKE ALL ON ROUTINES FROM {revokees}",
        f"{default_for} REVOKE ALL ON SCHEMAS FROM {revokees}",
        f"{default_for} REVOKE ALL ON TYPES FROM {business}",
        # Schema-specific defaults.
        f"{in_schema} REVOKE ALL ON TABLES FROM {revokees}",
        f"{in_schema} REVOKE ALL ON SEQUENCES FROM {revokees}",
        f"{in_schema} REVOKE ALL ON ROUTINES FROM {revokees}",
        f"{in_schema} REVOKE ALL ON TYPES FROM {business}",
    ]
    for table in sorted(tables):
        column_list = ", ".join(_quote(connection, column) for column in columns[table])
        statements.append(
            f"REVOKE ALL ({column_list}) ON {TRUSTED_SCHEMA}.{_quote(connection, table)} "
            f"FROM {revokees} CASCADE"
        )
    for role, manifest in (
        (RUNTIME_ROLE, RUNTIME_TABLE_ACCESS),
        (PROVISIONER_ROLE, PROVISIONER_TABLE_ACCESS),
    ):
        for table, access in sorted(manifest.items()):
            target = f"{TRUSTED_SCHEMA}.{_quote(connection, table)}"
            if access.privileges:
                statements.append(
                    f"GRANT {', '.join(sorted(access.privileges))} ON {target} TO {role}"
                )
            if access.insert_columns:
                cols = ", ".join(_quote(connection, column) for column in access.insert_columns)
                statements.append(f"GRANT INSERT ({cols}) ON {target} TO {role}")
            if access.runtime_update_columns:
                cols = ", ".join(
                    _quote(connection, column) for column in access.runtime_update_columns
                )
                statements.append(f"GRANT UPDATE ({cols}) ON {target} TO {role}")
    for statement in statements:
        connection.exec_driver_sql(statement)
    postcondition = acl_postcondition_violations(connection, database_name)
    if postcondition:
        raise DatabaseRoleError(
            f"Privilege application did not reach the expected ACLs: {'; '.join(postcondition)}."
        )
    logger.info("database_privileges_applied tables=%s", len(tables))


# --- Command line ----------------------------------------------------------------------------

_SECRET_ENVIRONMENT = (
    "DATABASE_ADMIN_URL",
    MIGRATION_DATABASE_URL_VARIABLE,
    "OSCAL_OWNER_DB_PASSWORD",
    "OSCAL_RUNTIME_DB_PASSWORD",
    "OSCAL_PROVISIONER_DB_PASSWORD",
)
_URL_PASSWORD = re.compile(r"(?P<prefix>[a-z][a-z0-9+.-]*://[^:/@\s]*):[^@\s]*@", re.IGNORECASE)


def redact(message: str, secrets: Iterable[str] = ()) -> str:
    """Remove URL passwords, known secrets and SQLAlchemy statement/parameter echoes."""
    message = message.split("\n[SQL:", 1)[0].split("\n[parameters:", 1)[0]
    message = _URL_PASSWORD.sub(r"\g<prefix>:***@", message)
    for secret in sorted({value for value in secrets if value}, key=len, reverse=True):
        message = message.replace(secret, "***")
    return message


def _environment_secrets() -> list[str]:
    secrets: list[str] = []
    for name in _SECRET_ENVIRONMENT:
        value = os.environ.get(name)
        if not value:
            continue
        secrets.append(value)
        if "://" in value:
            try:
                password = make_url(value).password
            except Exception:  # noqa: BLE001 - malformed URLs are still redacted as a whole
                password = None
            if password:
                secrets.append(str(password))
    return secrets


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise DatabaseRoleError(f"Set {name}.")
    return value


def main(argv: list[str] | None = None) -> int:
    import psycopg

    parser = argparse.ArgumentParser(prog="python -m app.persistence.database_roles")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser(
        "bootstrap-roles",
        help="Cluster-level: create/normalize roles (DATABASE_ADMIN_URL, OSCAL_*_DB_PASSWORD).",
    )
    commands.add_parser(
        "apply-privileges",
        help=f"Database-level: apply ACLs as {OWNER_ROLE} ({MIGRATION_DATABASE_URL_VARIABLE}).",
    )
    arguments = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)
    try:
        if arguments.command == "bootstrap-roles":
            bootstrap_roles(
                _required_environment("DATABASE_ADMIN_URL"),
                RolePasswords(
                    owner=_required_environment("OSCAL_OWNER_DB_PASSWORD"),
                    runtime=_required_environment("OSCAL_RUNTIME_DB_PASSWORD"),
                    provisioner=_required_environment("OSCAL_PROVISIONER_DB_PASSWORD"),
                ),
            )
        else:
            engine = create_role_engine(
                _required_environment(MIGRATION_DATABASE_URL_VARIABLE),
                OWNER_ROLE,
                poolclass=NullPool,
            )
            try:
                with engine.begin() as connection:
                    apply_privileges(connection)
            finally:
                engine.dispose()
    except DatabaseRoleError as error:
        print(f"error: {redact(str(error), _environment_secrets())}", file=sys.stderr)
        return 1
    except (SQLAlchemyError, psycopg.Error) as error:
        original = getattr(error, "orig", None) or error
        sqlstate = getattr(original, "sqlstate", None)
        lines = str(original).strip().splitlines()
        detail = redact(lines[0] if lines else "", _environment_secrets())
        state = f", SQLSTATE {sqlstate}" if sqlstate else ""
        print(
            f"error: database operation failed ({type(original).__name__}{state}): {detail}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
