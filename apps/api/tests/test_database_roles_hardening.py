# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""29.1a hardening evidence: column-level UPDATE, role and ACL contamination, bootstrap.

Column-level checks use ``UPDATE ... SET c = c WHERE false``: PostgreSQL checks column
privileges for the whole statement before reading any row, so the statement proves the
privilege without depending on fixture rows.

Contamination tests change cluster-wide role state and therefore require
``TEST_DATABASE_ADMIN_URL`` for a dedicated, disposable cluster (verified by the
``admin_url`` fixture). Every test restores the contract and asserts it afterwards.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from uuid import uuid4

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from app.persistence import database_roles
from app.persistence.database_roles import (
    ALL_ROLES,
    OWNER_ROLE,
    PROVISIONER_ROLE,
    RUNTIME_ROLE,
    RUNTIME_TABLE_ACCESS,
    DatabaseRoleError,
    RolePasswords,
    TableClass,
    acl_postcondition_violations,
    apply_privileges,
    bootstrap_roles,
    create_role_engine,
    role_contract_violations,
    role_password_statement,
)

pytestmark = [pytest.mark.integration, pytest.mark.database_roles]

INSUFFICIENT_PRIVILEGE = "42501"
PASSWORD_VARIABLES = (
    "OSCAL_OWNER_DB_PASSWORD",
    "OSCAL_RUNTIME_DB_PASSWORD",
    "OSCAL_PROVISIONER_DB_PASSWORD",
)


def _probe(table: str, column: str) -> str:
    return f'UPDATE public."{table}" SET "{column}" = "{column}" WHERE false'


def _denied(engine: Engine, statement: str) -> str:
    with engine.connect() as connection:
        with pytest.raises(DBAPIError) as raised:
            with connection.begin():
                connection.exec_driver_sql(statement)
    return raised.value.orig.sqlstate  # type: ignore[union-attr]


def _allowed(engine: Engine, statement: str) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(statement)
        finally:
            transaction.rollback()


_ALLOWED = sorted(
    (table, column)
    for table, access in RUNTIME_TABLE_ACCESS.items()
    for column in access.runtime_update_columns
)
_PROTECTED = sorted(
    (table, column)
    for table, access in RUNTIME_TABLE_ACCESS.items()
    for column in access.protected_columns
)
_NO_UPDATE_TABLES = sorted(
    table for table, access in RUNTIME_TABLE_ACCESS.items() if not access.runtime_update_columns
)
# Critical identity, scope, provenance and publication columns named independently of the
# manifest so that a manifest regression cannot silently reclassify them.
_CRITICAL = [
    ("control_implementations", "tenant_id"),
    ("control_implementations", "catalog_id"),
    ("control_implementations", "revision_id"),
    ("control_implementations", "oscal_control_id"),
    ("control_implementations", "created_by"),
    ("control_implementations", "provenance_complete"),
    ("profiles", "tenant_id"),
    ("profile_imports", "revision_id"),
    ("mapping_collections", "created_by"),
    ("component_definitions", "tenant_id"),
    ("information_systems", "tenant_id"),
    ("system_components", "oscal_component_uuid"),
    ("system_components", "source_snapshot_id"),
    ("system_security_plans", "revision_id"),
    ("system_security_plans", "system_id"),
    ("system_security_plan_implementations", "implementation_id"),
    ("assessment_plans", "system_security_plan_version_id"),
    ("assessment_plans", "assessment_type"),
    ("assessment_results", "assessment_plan_version_id"),
    ("assessment_results", "source_document_uuid"),
    ("assessment_results", "source_provenance"),
    ("assessment_results", "source_content_sha256"),
    ("catalog_revisions", "content"),
    ("catalog_revisions", "lifecycle_status"),
    ("catalog_revisions", "published_at"),
    ("catalogs", "tenant_id"),
    ("user_identities", "issuer"),
    ("user_identities", "subject"),
    ("user_identities", "id"),
    ("user_identities", "actor_kind"),
    ("user_identities", "identity_assurance"),
    ("system_security_plan_versions", "oscal_document_uuid"),
    ("assessment_plan_versions", "system_security_plan_version_id"),
    ("assessment_plan_versions", "assessment_type"),
    ("assessment_result_versions", "oscal_document_uuid"),
    ("component_definition_snapshots", "document"),
    ("tenants", "slug"),
    ("tenant_memberships", "role"),
]


# --- Column-level UPDATE -------------------------------------------------------------------


@pytest.mark.parametrize(("table", "column"), _ALLOWED)
def test_runtime_may_update_allowlisted_column(
    table: str, column: str, runtime_engine: Engine
) -> None:
    _allowed(runtime_engine, _probe(table, column))


@pytest.mark.parametrize(("table", "column"), _PROTECTED)
def test_runtime_may_not_update_protected_column(
    table: str, column: str, runtime_engine: Engine
) -> None:
    assert _denied(runtime_engine, _probe(table, column)) == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize(("table", "column"), _CRITICAL)
def test_runtime_may_not_update_critical_column(
    table: str, column: str, runtime_engine: Engine
) -> None:
    assert _denied(runtime_engine, _probe(table, column)) == INSUFFICIENT_PRIVILEGE


@pytest.mark.parametrize("table", _NO_UPDATE_TABLES)
def test_runtime_may_not_update_any_column_of_tables_without_allowlist(
    table: str, runtime_engine: Engine, owner_engine: Engine
) -> None:
    with owner_engine.connect() as connection:
        columns = (
            connection.execute(
                text(
                    "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(:table) "
                    "AND attnum > 0 AND NOT attisdropped"
                ),
                {"table": f"public.{table}"},
            )
            .scalars()
            .all()
        )
    assert columns
    for column in columns:
        assert _denied(runtime_engine, _probe(table, column)) == INSUFFICIENT_PRIVILEGE


def test_effective_update_privileges_equal_manifest(
    runtime_engine: Engine, owner_engine: Engine
) -> None:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.relname, a.attname, "
                "has_table_privilege(:role, c.oid, 'UPDATE') AS table_wide, "
                "has_column_privilege(:role, c.oid, a.attnum, 'UPDATE') AS column_update "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "JOIN pg_attribute a ON a.attrelid = c.oid "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
                "AND a.attnum > 0 AND NOT a.attisdropped"
            ),
            {"role": RUNTIME_ROLE},
        ).all()
    assert not [row for row in rows if row.table_wide]
    actual = {(row.relname, row.attname) for row in rows if row.column_update}
    assert actual == set(_ALLOWED)


_FORMER_LOCK_ONLY = {
    "catalogs": "updated_at",
    "catalog_revisions": "updated_at",
    "system_security_plan_implementations": "created_at",
}
_REVISION_LOCK_TRIGGER_FUNCTIONS = (
    "lock_component_definition_source_revision",
    "lock_implementation_revision",
    "lock_mapping_member_revision",
    "lock_profile_import_revision",
    "lock_system_security_plan_revision",
)


@pytest.mark.parametrize(("table", "column"), sorted(_FORMER_LOCK_ONLY.items()))
@pytest.mark.parametrize(
    "clause", ["FOR UPDATE", "FOR NO KEY UPDATE", "FOR SHARE", "FOR KEY SHARE"]
)
def test_removed_lock_only_privileges_are_denied(
    table: str, column: str, clause: str, runtime_engine: Engine
) -> None:
    """TB-ADR29-02 (29.1b): the former lock-only columns grant neither UPDATE nor row locks."""
    assert _denied(runtime_engine, _probe(table, column)) == INSUFFICIENT_PRIVILEGE
    statement = f"SELECT 1 FROM public.{table} WHERE false {clause}"
    assert _denied(runtime_engine, statement) == INSUFFICIENT_PRIVILEGE
    assert table in _NO_UPDATE_TABLES
    assert not RUNTIME_TABLE_ACCESS[table].transitional_lock_columns


def test_revision_lock_triggers_run_as_owner_with_fixed_search_path(owner_engine: Engine) -> None:
    with owner_engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT p.proname, p.prosecdef, pg_get_userbyid(p.proowner) AS owner, "
                "p.proconfig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname = ANY(:names) ORDER BY p.proname"
            ),
            {"names": list(_REVISION_LOCK_TRIGGER_FUNCTIONS)},
        ).all()
        executable = connection.execute(
            text(
                "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'public' AND p.proname = ANY(:names) "
                "AND (has_function_privilege(:runtime, p.oid, 'EXECUTE') "
                "OR has_function_privilege('public', p.oid, 'EXECUTE'))"
            ),
            {"names": list(_REVISION_LOCK_TRIGGER_FUNCTIONS), "runtime": RUNTIME_ROLE},
        ).all()
    assert [row.proname for row in rows] == list(_REVISION_LOCK_TRIGGER_FUNCTIONS)
    for row in rows:
        assert row.prosecdef is True
        assert row.owner == OWNER_ROLE
        assert row.proconfig == ["search_path=public, pg_temp"]
    assert executable == []


@pytest.mark.parametrize(
    "table",
    sorted(t for t, a in RUNTIME_TABLE_ACCESS.items() if a.classification is TableClass.IMMUTABLE),
)
def test_immutable_versions_cannot_be_locked_for_update(table: str, runtime_engine: Engine) -> None:
    statement = f"SELECT 1 FROM public.{table} WHERE false FOR UPDATE"
    assert _denied(runtime_engine, statement) == INSUFFICIENT_PRIVILEGE


# --- Cluster-level contamination (dedicated disposable cluster) -----------------------------


@pytest.fixture
def role_passwords() -> RolePasswords:
    values = [os.environ.get(name, "") for name in PASSWORD_VARIABLES]
    if not all(values):
        pytest.fail(f"Cluster-level role tests require {', '.join(PASSWORD_VARIABLES)}.")
    return RolePasswords(*values)


@pytest.fixture
def admin_engine(admin_url: str) -> Iterator[Engine]:
    engine = create_engine(admin_url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
    yield engine
    engine.dispose()


@pytest.fixture
def restore_contract(
    admin_engine: Engine,
    admin_url: str,
    role_passwords: RolePasswords,
    owner_engine: Engine,
    database_role_urls: dict[str, str],
) -> Iterator[Callable[[str], None]]:
    """Register admin cleanup SQL; afterwards re-bootstrap, re-apply ACLs and verify."""
    cleanup: list[str] = []
    yield cleanup.append
    with admin_engine.connect() as connection:
        for statement in reversed(cleanup):
            connection.exec_driver_sql(statement)
    bootstrap_roles(admin_url, role_passwords)
    owner = create_role_engine(database_role_urls[OWNER_ROLE], OWNER_ROLE, poolclass=NullPool)
    try:
        with owner.begin() as connection:
            apply_privileges(connection)
        with owner.connect() as connection:
            assert role_contract_violations(connection) == []
            database = connection.exec_driver_sql("SELECT current_database()").scalar_one()
            assert acl_postcondition_violations(connection, database) == []
    finally:
        owner.dispose()


def _contract(admin_engine: Engine) -> list[str]:
    with admin_engine.connect() as connection:
        return role_contract_violations(connection)


def _fresh_runtime(database_role_urls: dict[str, str]) -> None:
    engine = create_role_engine(database_role_urls[RUNTIME_ROLE], RUNTIME_ROLE, poolclass=NullPool)
    try:
        with engine.connect():
            pass
    finally:
        engine.dispose()


def test_transitive_membership_of_runtime_is_detected_on_connect(
    admin_engine: Engine, restore_contract, database_role_urls: dict[str, str]
) -> None:
    inner, outer = f"contaminant_{uuid4().hex[:8]}", f"contaminant_{uuid4().hex[:8]}"
    with admin_engine.connect() as connection:
        connection.exec_driver_sql(f"CREATE ROLE {outer} NOLOGIN")
        restore_contract(f"DROP ROLE IF EXISTS {outer}")
        connection.exec_driver_sql(f"CREATE ROLE {inner} NOLOGIN IN ROLE {outer}")
        restore_contract(f"DROP ROLE IF EXISTS {inner}")
        connection.exec_driver_sql(f"GRANT {inner} TO {RUNTIME_ROLE}")
        restore_contract(f"REVOKE {inner} FROM {RUNTIME_ROLE}")
    violations = _contract(admin_engine)
    assert f"role {RUNTIME_ROLE} is a member of role {inner}" in violations
    assert f"role {RUNTIME_ROLE} can assume role {outer}" in violations
    with pytest.raises(DatabaseRoleError, match="isolation contract violated"):
        _fresh_runtime(database_role_urls)


def test_bootstrap_refuses_external_member_without_any_change(
    admin_engine: Engine,
    admin_url: str,
    restore_contract,
    role_passwords: RolePasswords,
) -> None:
    member = f"contaminant_{uuid4().hex[:8]}"
    with admin_engine.connect() as connection:
        connection.exec_driver_sql(f"CREATE ROLE {member} NOLOGIN")
        restore_contract(f"DROP ROLE IF EXISTS {member}")
        connection.exec_driver_sql(f"GRANT {RUNTIME_ROLE} TO {member}")
        restore_contract(f"REVOKE {RUNTIME_ROLE} FROM {member}")
        # A normalizable deviation that the refused bootstrap must leave untouched.
        connection.exec_driver_sql(f"ALTER ROLE {RUNTIME_ROLE} CREATEDB")
    with pytest.raises(DatabaseRoleError, match=f"role {member} is a member of application role"):
        bootstrap_roles(admin_url, role_passwords)
    with admin_engine.connect() as connection:
        createdb = connection.exec_driver_sql(
            f"SELECT rolcreatedb FROM pg_roles WHERE rolname = '{RUNTIME_ROLE}'"
        ).scalar_one()
    assert createdb, "a refused bootstrap must not change any role"
    assert f"role {member} is a member of role {RUNTIME_ROLE}" in _contract(admin_engine)


def test_bootstrap_normalizes_attributes_settings_and_memberships(
    admin_engine: Engine,
    admin_url: str,
    restore_contract,
    role_passwords: RolePasswords,
) -> None:
    group = f"contaminant_{uuid4().hex[:8]}"
    with admin_engine.connect() as connection:
        connection.exec_driver_sql(f"CREATE ROLE {group} NOLOGIN")
        restore_contract(f"DROP ROLE IF EXISTS {group}")
        connection.exec_driver_sql(f"GRANT {group} TO {RUNTIME_ROLE}")
        connection.exec_driver_sql(f"ALTER ROLE {RUNTIME_ROLE} CREATEDB INHERIT")
        connection.exec_driver_sql(f"ALTER ROLE {RUNTIME_ROLE} SET search_path = pg_temp, public")
        database = connection.exec_driver_sql("SELECT current_database()").scalar_one()
        connection.exec_driver_sql(
            f"ALTER ROLE {OWNER_ROLE} IN DATABASE \"{database}\" SET work_mem = '8MB'"
        )
    before = _contract(admin_engine)
    assert any("forbidden attribute CREATEDB" in item for item in before)
    assert any("forbidden attribute INHERIT" in item for item in before)
    assert any(f"{RUNTIME_ROLE} has persistent role-specific settings" in i for i in before)
    assert any(f"{OWNER_ROLE} has persistent role-specific settings" in i for i in before)
    assert f"role {RUNTIME_ROLE} is a member of role {group}" in before
    bootstrap_roles(admin_url, role_passwords)
    bootstrap_roles(admin_url, role_passwords)  # idempotent
    assert _contract(admin_engine) == []


def test_bootstrap_and_apply_privileges_refuse_foreign_owned_objects(
    admin_engine: Engine,
    admin_url: str,
    restore_contract,
    role_passwords: RolePasswords,
    owner_engine: Engine,
) -> None:
    name = f"foreign_{uuid4().hex[:8]}"
    with admin_engine.connect() as connection:
        connection.exec_driver_sql(f"CREATE TABLE public.{name} (id int)")
        restore_contract(f"DROP TABLE IF EXISTS public.{name}")
    with pytest.raises(DatabaseRoleError, match=f"relation {name}"):
        bootstrap_roles(admin_url, role_passwords)
    with pytest.raises(DatabaseRoleError, match=name):
        with owner_engine.begin() as connection:
            apply_privileges(connection)


def test_bootstrap_requires_superuser_outside_application_roles(
    database_role_urls: dict[str, str], role_passwords: RolePasswords
) -> None:
    with pytest.raises(DatabaseRoleError, match="separate PostgreSQL superuser"):
        bootstrap_roles(database_role_urls[OWNER_ROLE], role_passwords)


def test_role_passwords_are_stored_as_client_computed_scram_verifiers(
    admin_engine: Engine, role_passwords: RolePasswords
) -> None:
    with admin_engine.connect() as connection:
        raw = connection.connection.driver_connection
        statement = role_password_statement(
            raw, RUNTIME_ROLE, role_passwords.runtime, exists=True
        ).as_string(raw)
        assert role_passwords.runtime not in statement
        assert "SCRAM-SHA-256$4096:" in statement
        verifiers = dict(
            connection.exec_driver_sql(
                "SELECT rolname, rolpassword FROM pg_authid WHERE rolname = ANY(%(r)s)",
                {"r": list(ALL_ROLES)},
            ).all()
        )
    assert set(verifiers) == set(ALL_ROLES)
    for role in ALL_ROLES:
        assert verifiers[role].startswith("SCRAM-SHA-256$")
        assert role_passwords.for_role(role) not in verifiers[role]


def test_bootstrap_failure_output_never_contains_credentials(
    admin_url: str,
    role_passwords: RolePasswords,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wrong = "wrong-admin-password-" + uuid4().hex
    url = make_url(admin_url).set(password=wrong).render_as_string(hide_password=False)
    monkeypatch.setenv("DATABASE_ADMIN_URL", url)
    for name, value in zip(
        PASSWORD_VARIABLES,
        (role_passwords.owner, role_passwords.runtime, role_passwords.provisioner),
        strict=True,
    ):
        monkeypatch.setenv(name, value)
    assert database_roles.main(["bootstrap-roles"]) == 1
    output = capsys.readouterr()
    combined = output.out + output.err
    assert "error:" in output.err
    for secret in (wrong, role_passwords.owner, role_passwords.runtime, role_passwords.provisioner):
        assert secret not in combined


# --- ACL contamination ---------------------------------------------------------------------


def test_apply_privileges_normalizes_widened_runtime_grants(
    owner_engine: Engine, runtime_engine: Engine, restore_contract
) -> None:
    with owner_engine.begin() as connection:
        connection.exec_driver_sql(f"GRANT UPDATE ON public.profiles TO {RUNTIME_ROLE}")
        connection.exec_driver_sql(
            f"GRANT SELECT ON public.tenants TO {RUNTIME_ROLE} WITH GRANT OPTION"
        )
        connection.exec_driver_sql("GRANT SELECT ON public.alembic_version TO PUBLIC")
        connection.exec_driver_sql(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER_ROLE} IN SCHEMA public "
            f"GRANT SELECT ON TABLES TO {RUNTIME_ROLE}"
        )
        database = connection.exec_driver_sql("SELECT current_database()").scalar_one()
        violations = acl_postcondition_violations(connection, database)
    assert any("relation profiles: UPDATE to oscal_runtime" in item for item in violations)
    assert any("WITH GRANT OPTION to oscal_runtime" in item for item in violations)
    assert any("alembic_version: SELECT to PUBLIC" in item for item in violations)
    assert any(item.startswith("unexpected default r schema") for item in violations)
    _allowed(runtime_engine, _probe("profiles", "tenant_id"))
    with owner_engine.begin() as connection:
        apply_privileges(connection)
    assert _denied(runtime_engine, _probe("profiles", "tenant_id")) == INSUFFICIENT_PRIVILEGE


def test_apply_privileges_refuses_unknown_grantee_and_grantor_without_change(
    admin_engine: Engine, owner_engine: Engine, restore_contract
) -> None:
    outsider = f"contaminant_{uuid4().hex[:8]}"
    with admin_engine.connect() as connection:
        connection.exec_driver_sql(f"CREATE ROLE {outsider} NOLOGIN")
        restore_contract(f"DROP ROLE IF EXISTS {outsider}")
        restore_contract(f"DROP OWNED BY {outsider} CASCADE")
    with owner_engine.begin() as connection:
        connection.exec_driver_sql(f"GRANT USAGE ON SCHEMA public TO {outsider}")
        connection.exec_driver_sql(
            f"GRANT SELECT ON public.tenants TO {outsider} WITH GRANT OPTION"
        )
        connection.exec_driver_sql(
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER_ROLE} GRANT EXECUTE ON ROUTINES "
            f"TO {outsider}"
        )
    restore_contract(f"REVOKE ALL ON SCHEMA public FROM {outsider} CASCADE")
    restore_contract(
        f"ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER_ROLE} REVOKE ALL ON ROUTINES FROM {outsider}"
    )
    restore_contract(f"REVOKE ALL ON public.tenants FROM {outsider} CASCADE")
    with admin_engine.connect() as connection:
        connection.exec_driver_sql(f"SET ROLE {outsider}")
        connection.exec_driver_sql(f"GRANT SELECT ON public.tenants TO {RUNTIME_ROLE}")
        connection.exec_driver_sql("RESET ROLE")
    with pytest.raises(DatabaseRoleError) as raised:
        with owner_engine.begin() as connection:
            apply_privileges(connection)
    message = str(raised.value)
    assert f"relation tenants: SELECT WITH GRANT OPTION to {outsider} by {OWNER_ROLE}" in message
    assert f"relation tenants: SELECT to {RUNTIME_ROLE} by {outsider}" in message
    assert f"default f global {OWNER_ROLE}: EXECUTE to {outsider}" in message
    with owner_engine.connect() as connection:
        still_granted = connection.execute(
            text("SELECT has_table_privilege(:role, 'public.tenants', 'SELECT')"),
            {"role": outsider},
        ).scalar_one()
    assert still_granted, "refused privilege application must not revoke anything"


def test_apply_privileges_normalizes_maintain_database_schema_routine_and_global_defaults(
    owner_engine: Engine, restore_contract
) -> None:
    with owner_engine.begin() as connection:
        database = connection.exec_driver_sql("SELECT current_database()").scalar_one()
        for statement in (
            f"GRANT MAINTAIN ON public.tenants TO {RUNTIME_ROLE}",
            f'GRANT CREATE, TEMPORARY ON DATABASE "{database}" TO {RUNTIME_ROLE}, PUBLIC',
            f"GRANT CREATE ON SCHEMA public TO {RUNTIME_ROLE}, PUBLIC",
            f"GRANT EXECUTE ON FUNCTION public.protect_ssp_immutable_records() TO {RUNTIME_ROLE}",
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER_ROLE} GRANT ALL ON TABLES TO {RUNTIME_ROLE}",
            f"ALTER DEFAULT PRIVILEGES FOR ROLE {OWNER_ROLE} GRANT EXECUTE ON ROUTINES TO PUBLIC",
        ):
            connection.exec_driver_sql(statement)
        before = acl_postcondition_violations(connection, database)
    assert any("tenants: MAINTAIN to oscal_runtime" in item for item in before)
    assert any(f"database {database}: CREATE to PUBLIC" in item for item in before)
    assert any("schema public: CREATE to oscal_runtime" in item for item in before)
    assert any("routine protect_ssp_immutable_records()" in item for item in before)
    assert any(item.startswith("unexpected default r global") for item in before)
    assert any(
        "global default privileges grant EXECUTE" in item or "default f global" in item
        for item in before
    )

    with owner_engine.begin() as connection:
        apply_privileges(connection)
    with owner_engine.connect() as connection:
        assert acl_postcondition_violations(connection, database) == []
        connection.rollback()
        transaction = connection.begin()
        try:
            connection.exec_driver_sql("CREATE TABLE public.zz_after_cleanup (id integer)")
            connection.exec_driver_sql(
                "CREATE FUNCTION public.zz_after_cleanup() RETURNS integer "
                "LANGUAGE sql AS 'SELECT 1'"
            )
            granted = connection.execute(
                text(
                    "SELECT has_table_privilege(:r, 'public.zz_after_cleanup', 'SELECT') "
                    "OR has_table_privilege(:r, 'public.zz_after_cleanup', 'MAINTAIN') "
                    "OR has_function_privilege(:r, 'public.zz_after_cleanup()', 'EXECUTE') "
                    "OR has_function_privilege('public', 'public.zz_after_cleanup()', 'EXECUTE') "
                    "OR has_database_privilege(:r, current_database(), 'CREATE, TEMPORARY') "
                    "OR has_schema_privilege(:r, 'public', 'CREATE') "
                    "OR has_table_privilege(:r, 'public.tenants', 'MAINTAIN')"
                ),
                {"r": RUNTIME_ROLE},
            ).scalar_one()
        finally:
            transaction.rollback()
    assert granted is False


def test_apply_privileges_rolls_back_completely_when_postcondition_fails(
    owner_engine: Engine, runtime_engine: Engine, restore_contract, monkeypatch: pytest.MonkeyPatch
) -> None:
    with owner_engine.begin() as connection:
        connection.exec_driver_sql(f"GRANT UPDATE ON public.profiles TO {RUNTIME_ROLE}")
    impossible = ("relation", "zz_missing", RUNTIME_ROLE, OWNER_ROLE, "SELECT", False)
    original = database_roles.expected_acl_entries
    monkeypatch.setattr(
        database_roles, "expected_acl_entries", lambda db: original(db) | {impossible}
    )
    with pytest.raises(DatabaseRoleError, match="did not reach the expected ACLs"):
        with owner_engine.begin() as connection:
            apply_privileges(connection)
    monkeypatch.undo()
    # The failed run's REVOKEs were rolled back: the contamination is still present.
    _allowed(runtime_engine, _probe("profiles", "tenant_id"))


@pytest.mark.parametrize(
    ("member", "group"),
    [
        (RUNTIME_ROLE, OWNER_ROLE),
        (PROVISIONER_ROLE, OWNER_ROLE),
        (RUNTIME_ROLE, PROVISIONER_ROLE),
        (PROVISIONER_ROLE, RUNTIME_ROLE),
    ],
)
def test_membership_between_application_roles_is_detected_and_blocks_all_entry_points(
    member: str,
    group: str,
    admin_engine: Engine,
    restore_contract,
    database_role_urls: dict[str, str],
    owner_engine: Engine,
) -> None:
    with admin_engine.connect() as connection:
        connection.exec_driver_sql(f"GRANT {group} TO {member} WITH INHERIT FALSE")
        restore_contract(f"REVOKE {group} FROM {member}")
    violations = _contract(admin_engine)
    assert f"role {member} is a member of role {group}" in violations
    assert f"role {member} can assume role {group}" in violations
    engine = create_role_engine(database_role_urls[member], member, poolclass=NullPool)
    try:
        with pytest.raises(DatabaseRoleError, match="isolation contract violated"):
            with engine.connect():
                pass
    finally:
        engine.dispose()
    fresh_owner = create_role_engine(database_role_urls[OWNER_ROLE], OWNER_ROLE, poolclass=NullPool)
    try:
        with pytest.raises(DatabaseRoleError, match="isolation contract violated"):
            with fresh_owner.begin() as connection:
                apply_privileges(connection)
    finally:
        fresh_owner.dispose()


def test_pooled_connection_with_changed_identity_is_replaced_on_checkout(
    database_role_urls: dict[str, str],
) -> None:
    # oscal_owner is implicitly a member of pg_database_owner; it is the only role change an
    # application role can make, and serves to simulate a pooled connection whose effective
    # role drifted (e.g. a leaked SET ROLE).
    engine = create_role_engine(
        database_role_urls[OWNER_ROLE], OWNER_ROLE, pool_size=1, max_overflow=0
    )
    try:
        with engine.connect() as connection:
            first = connection.connection.driver_connection
            connection.exec_driver_sql("SET ROLE pg_database_owner")
            connection.commit()
            assert connection.exec_driver_sql("SELECT current_user").scalar_one() == (
                "pg_database_owner"
            )
        with engine.connect() as connection:
            identity = connection.exec_driver_sql("SELECT current_user, session_user").one()
            replaced = connection.connection.driver_connection is not first
    finally:
        engine.dispose()
    assert tuple(identity) == (OWNER_ROLE, OWNER_ROLE)
    assert replaced
