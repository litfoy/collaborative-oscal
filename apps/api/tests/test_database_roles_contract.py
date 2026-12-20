# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Database-independent checks of the explicit runtime privilege classification."""

import pytest
from sqlalchemy import DefaultClause, FetchedValue
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateColumn

from app.persistence import database_roles
from app.persistence.database_roles import (
    PROVISIONER_TABLE_ACCESS,
    RUNTIME_TABLE_ACCESS,
    DatabaseRoleError,
    RolePasswords,
    RuntimeTableAccess,
    TableClass,
    column_classification_violations,
    create_role_engine,
    expected_acl_entries,
    redact,
    unexpected_external_acl_entries,
)
from app.persistence.models import Base
from tests.database_role_harness import (
    ADMIN_URL_VARIABLE,
    ROLE_URL_VARIABLES,
    RoleHarnessConfigurationError,
    load_admin_url,
    load_role_urls,
    unmarked_database_tests,
)

VERSION_TABLES = {
    "system_security_plan_versions",
    "assessment_plan_versions",
    "assessment_result_versions",
    "component_definition_snapshots",
}


def test_every_mapped_table_and_migration_table_is_classified_exactly() -> None:
    assert set(RUNTIME_TABLE_ACCESS) == set(Base.metadata.tables) | {"alembic_version"}


def test_classified_columns_exist() -> None:
    for name, access in RUNTIME_TABLE_ACCESS.items():
        if name == "alembic_version":
            continue
        columns = set(Base.metadata.tables[name].columns.keys())
        referenced = (
            set(access.insert_columns)
            | set(access.update_columns)
            | set(access.transitional_lock_columns)
        )
        assert referenced <= columns, name


def test_no_dangerous_or_unknown_privileges_are_granted() -> None:
    for access in RUNTIME_TABLE_ACCESS.values():
        assert access.privileges <= {"SELECT", "INSERT", "DELETE"}


def test_no_table_wide_update_and_every_update_table_is_fully_classified() -> None:
    columns = {name: list(table.columns.keys()) for name, table in Base.metadata.tables.items()}
    assert column_classification_violations(RUNTIME_TABLE_ACCESS, columns) == []
    for name, access in RUNTIME_TABLE_ACCESS.items():
        assert "UPDATE" not in access.privileges, name
        if access.runtime_update_columns:
            assert access.protected_columns, name


@pytest.mark.parametrize(
    "column",
    ["id", "tenant_id", "created_at", "created_by", "catalog_id", "revision_id", "system_id"],
)
def test_identity_scope_and_provenance_columns_are_never_runtime_updatable(column: str) -> None:
    # system_id is the documented NULL->value binding exception on control_implementations
    # (write-once enforced by trg_implementation_binding_write_once, ADR 0029 §9.5).
    exempt = {("control_implementations", "system_id")}
    for name, access in RUNTIME_TABLE_ACCESS.items():
        if (name, column) not in exempt:
            assert column not in access.update_columns, (name, column)
    assert "source_provenance" in RUNTIME_TABLE_ACCESS["assessment_results"].protected_columns
    assert "assessment_type" in RUNTIME_TABLE_ACCESS["assessment_plans"].protected_columns
    assert "assessment_type" not in RUNTIME_TABLE_ACCESS["assessment_plans"].update_columns


def test_implementations_are_created_unbound_but_remain_bindable() -> None:
    # PO decision B (ADR 0029 29.1c4a, migration c6d4a8e2f0b1): no runtime INSERT of the
    # binding or of provenance_complete; the write-once NULL->value binding stays updatable.
    access = RUNTIME_TABLE_ACCESS["control_implementations"]
    assert "INSERT" not in access.privileges
    for column in ("system_id", "system_component_id", "provenance_complete"):
        assert column not in access.insert_columns, column
    assert {"system_id", "system_component_id"} <= set(access.update_columns)
    assert "provenance_complete" in access.protected_columns
    assert {"id", "tenant_id", "catalog_id", "revision_id", "oscal_control_id"} <= set(
        access.insert_columns
    )


def test_implementation_binding_columns_are_never_rendered_by_orm_inserts() -> None:
    # FetchedValue (no DDL default): the ORM omits an unset or None binding from INSERT
    # instead of rendering an explicit NULL that the column ACL would refuse.
    table = Base.metadata.tables["control_implementations"]
    for column in ("system_id", "system_component_id", "provenance_complete"):
        default = table.c[column].server_default
        assert isinstance(default, FetchedValue) and not isinstance(default, DefaultClause)
        ddl = str(CreateColumn(table.c[column]).compile(dialect=postgresql.dialect()))
        assert "DEFAULT" not in ddl.upper(), ddl


def test_column_classification_detects_unclassified_stale_and_duplicate_columns() -> None:
    manifest = {
        "items": RuntimeTableAccess(
            TableClass.WORKING,
            frozenset({"SELECT"}),
            update_columns=("title", "gone"),
            protected_columns=("id", "title"),
        ),
        "plain": RuntimeTableAccess(TableClass.WORKING, protected_columns=("id",)),
    }
    violations = column_classification_violations(
        manifest, {"items": ["id", "title", "new_column"], "plain": ["id"]}
    )
    assert "items: privileges reference missing columns ['gone']" in violations
    assert "items: columns classified more than once ['title']" in violations
    assert "items: unclassified columns ['new_column']" in violations
    assert "plain: protected columns without UPDATE privileges" in violations


def test_unexpected_external_acl_entries_are_reported_not_normalized() -> None:
    entries = {
        ("relation", "tenants", "oscal_owner", "oscal_owner", "SELECT", False),
        ("relation", "tenants", "oscal_runtime", "oscal_owner", "UPDATE", True),
        ("relation", "tenants", "PUBLIC", "oscal_owner", "SELECT", False),
        ("type", "tenants", "PUBLIC", "oscal_owner", "USAGE", False),
        ("relation", "tenants", "reporting", "oscal_owner", "SELECT", False),
        ("relation", "profiles", "oscal_runtime", "reporting", "SELECT", False),
        ("type", "tenants", "oscal_runtime", "oscal_owner", "USAGE", False),
    }
    assert unexpected_external_acl_entries(entries) == [
        "relation profiles: SELECT to oscal_runtime by reporting",
        "relation tenants: SELECT to reporting by oscal_owner",
        "type tenants: USAGE to oscal_runtime by oscal_owner",
    ]


def test_expected_acls_contain_only_manifest_privileges() -> None:
    expected = expected_acl_entries("x_test")
    assert all(entry[3] == "oscal_owner" and not entry[5] for entry in expected)
    assert not [e for e in expected if e[0] == "relation" and e[4] == "UPDATE"]
    updates = {e[1] for e in expected if e[0] == "column" and e[4] == "UPDATE"}
    assert "profiles.title" in updates and "profiles.tenant_id" not in updates


def test_redact_removes_url_passwords_secrets_and_statement_echoes() -> None:
    message = (
        "connection to postgresql+psycopg://postgres:Sup3r-secret@db/x failed: "
        "token runtime-password-0001\n[SQL: ALTER ROLE x PASSWORD 'SCRAM-SHA-256$abc']\n"
        "[parameters: {'p': 'runtime-password-0001'}]"
    )
    redacted = redact(message, ["runtime-password-0001"])
    assert "Sup3r-secret" not in redacted
    assert "runtime-password-0001" not in redacted
    assert "SCRAM-SHA-256" not in redacted
    assert "postgres:***@db" in redacted


def test_command_line_redacts_configuration_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = "do-not-print-0123456789"
    monkeypatch.setenv("DATABASE_ADMIN_URL", f"postgresql+psycopg://postgres:{secret}@db/x_test")
    monkeypatch.setenv("OSCAL_OWNER_DB_PASSWORD", secret)
    monkeypatch.setenv("OSCAL_RUNTIME_DB_PASSWORD", secret)
    monkeypatch.setenv("OSCAL_PROVISIONER_DB_PASSWORD", "another-0123456789")
    assert database_roles.main(["bootstrap-roles"]) == 1
    output = capsys.readouterr()
    assert "distinct" in output.err
    assert secret not in output.out + output.err


class _Item:
    def __init__(self, nodeid: str, fixtures: tuple[str, ...], integration: bool) -> None:
        self.nodeid = nodeid
        self.fixturenames = fixtures
        self._integration = integration

    def get_closest_marker(self, name: str) -> object | None:
        return object() if name == "integration" and self._integration else None


def test_collection_guard_reports_unmarked_database_tests() -> None:
    items = [
        _Item("a::marked", ("db_engine",), True),
        _Item("b::unmarked", ("postgres_url",), False),
        _Item("c::unit", ("monkeypatch",), False),
        _Item("d::admin", ("admin_url",), False),
    ]
    assert unmarked_database_tests(items) == ["b::unmarked", "d::admin"]


def test_admin_url_must_be_separate_superuser_on_same_test_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_role_urls(monkeypatch)
    role_urls = load_role_urls() or {}
    monkeypatch.delenv(ADMIN_URL_VARIABLE, raising=False)
    assert load_admin_url(role_urls) is None
    monkeypatch.setenv(
        ADMIN_URL_VARIABLE, "postgresql+psycopg://postgres:admin-pass@db:5432/x_test"
    )
    assert load_admin_url(role_urls)
    monkeypatch.setenv(
        ADMIN_URL_VARIABLE, "postgresql+psycopg://oscal_owner:owner-password-0001@db:5432/x_test"
    )
    with pytest.raises(RoleHarnessConfigurationError, match="separate administrative role"):
        load_admin_url(role_urls)
    monkeypatch.setenv(ADMIN_URL_VARIABLE, "postgresql+psycopg://postgres:admin-pass@db:5432/prod")
    with pytest.raises(RoleHarnessConfigurationError, match="same _test database"):
        load_admin_url(role_urls)


def test_immutable_and_administrative_tables_are_not_mutable_by_runtime() -> None:
    for name in VERSION_TABLES:
        access = RUNTIME_TABLE_ACCESS[name]
        assert access.classification is TableClass.IMMUTABLE
        assert access.privileges == {"SELECT", "INSERT"}
        assert not access.update_columns and not access.transitional_lock_columns
    for name in ("tenants", "tenant_memberships", "organizations"):
        access = RUNTIME_TABLE_ACCESS[name]
        assert access.privileges == {"SELECT"}
        assert not (access.insert_columns or access.update_columns)
    assert RUNTIME_TABLE_ACCESS["alembic_version"].privileges == frozenset()


def test_identity_keys_are_insert_only_for_runtime() -> None:
    access = RUNTIME_TABLE_ACCESS["user_identities"]
    assert access.privileges == {"SELECT"}
    assert {"issuer", "subject", "id"} <= set(access.insert_columns)
    assert set(access.update_columns) == {"display_name", "email", "updated_at"}


def test_no_transitional_lock_privileges_remain() -> None:
    """TB-ADR29-02 resolved in 29.1b: the installation gate replaced every lock-only grant."""
    transitional = {
        name: access.transitional_lock_columns
        for name, access in RUNTIME_TABLE_ACCESS.items()
        if access.transitional_lock_columns
    }
    assert transitional == {}
    for name in ("catalogs", "catalog_revisions", "system_security_plan_implementations"):
        access = RUNTIME_TABLE_ACCESS[name]
        assert not access.update_columns and not access.protected_columns
        assert "UPDATE" not in access.privileges


def test_provisioner_has_no_business_privileges_in_this_milestone() -> None:
    assert PROVISIONER_TABLE_ACCESS == {}


def test_role_engine_rejects_url_for_another_role_without_connecting() -> None:
    with pytest.raises(DatabaseRoleError, match="authenticates as 'oscal_owner'"):
        create_role_engine(
            "postgresql+psycopg://oscal_owner:x@127.0.0.1:1/example_test", "oscal_runtime"
        )
    with pytest.raises(DatabaseRoleError, match="Unknown database role"):
        create_role_engine("postgresql+psycopg://postgres:x@127.0.0.1:1/example_test", "postgres")


def test_role_passwords_must_be_distinct_and_long() -> None:
    with pytest.raises(DatabaseRoleError, match="distinct"):
        RolePasswords("a" * 20, "a" * 20, "b" * 20)
    with pytest.raises(DatabaseRoleError, match="at least"):
        RolePasswords("short", "b" * 20, "c" * 20)
    assert "a" * 20 not in repr(RolePasswords("a" * 20, "b" * 20, "c" * 20))


def _set_role_urls(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    base = {
        "oscal_owner": "postgresql+psycopg://oscal_owner:owner-password-0001@db:5432/x_test",
        "oscal_runtime": "postgresql+psycopg://oscal_runtime:runtime-password-01@db:5432/x_test",
        "oscal_provisioner": (
            "postgresql+psycopg://oscal_provisioner:provisioner-pass-1@db:5432/x_test"
        ),
    }
    base.update(overrides)
    for role, variable in ROLE_URL_VARIABLES.items():
        monkeypatch.setenv(variable, base[role])


def test_role_harness_accepts_complete_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_role_urls(monkeypatch)
    assert set(load_role_urls() or {}) == set(ROLE_URL_VARIABLES)


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {
                "oscal_runtime": "postgresql+psycopg://oscal_owner:runtime-password-01@db:5432/x_test"
            },
            "must authenticate as 'oscal_runtime'",
        ),
        (
            {"oscal_runtime": "postgresql+psycopg://oscal_runtime:runtime-password-01@db:5432/x"},
            "_test",
        ),
        (
            {
                "oscal_runtime": "postgresql+psycopg://oscal_runtime:runtime-password-01@db:5432/y_test"
            },
            "same _test database",
        ),
        (
            {
                "oscal_runtime": "postgresql+psycopg://oscal_runtime:owner-password-0001@db:5432/x_test"
            },
            "distinct password",
        ),
    ],
)
def test_role_harness_rejects_unsafe_configuration(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, str], message: str
) -> None:
    _set_role_urls(monkeypatch, **overrides)
    with pytest.raises(RoleHarnessConfigurationError, match=message):
        load_role_urls()


def test_role_harness_rejects_partial_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_role_urls(monkeypatch)
    monkeypatch.delenv("TEST_DATABASE_PROVISIONER_URL")
    with pytest.raises(RoleHarnessConfigurationError, match="TEST_DATABASE_PROVISIONER_URL"):
        load_role_urls()
