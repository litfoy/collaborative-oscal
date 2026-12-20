# PostgreSQL database roles (ADR 0029 §8, milestones 29.1a and 29.1b)

Status: foundation implemented for development and tests. **Not activated** for Compose or any
installation. Milestone 29.1b added the installation write gate and the command transaction
boundary (see [command-transactions.md](command-transactions.md)) and removed the transitional
lock-only privileges. Milestone 29.1c4a added the participation-journal schema without any
capture ([participation-journal.md](participation-journal.md)). Resource grants, journal
capture and personal SoD are not implemented; no claim is made that the ADR 0029 security
architecture is complete.

## Roles

| Role | Attributes | Purpose |
|---|---|---|
| `oscal_owner` | LOGIN, NOSUPERUSER, NOCREATEROLE, NOCREATEDB, NOREPLICATION, NOBYPASSRLS, NOINHERIT, no memberships | Owns the database, the `public` schema and every object in it; runs Alembic and `apply-privileges`; owner-controlled administrative setup and test fixtures/cleanup. |
| `oscal_runtime` | same attributes | Application/seed business credential with the explicit table/column privileges below. |
| `oscal_provisioner` | same attributes | Isolated credential boundary for later provisioning procedures. CONNECT and schema USAGE only. |

Role names are cluster-global; use one installation per PostgreSQL cluster (or a disposable
cluster for tests).

### Role isolation contract (validated, fail closed)

`NOINHERIT` alone does not prevent `SET ROLE`. The contract is therefore checked on the
effective catalog state (`role_contract_violations`), not on attributes alone:

- all three roles exist with exactly the attributes above;
- no `pg_auth_members` row has an application role as member **or** as granted role
  (direct memberships, grants into application roles by external roles, admin options);
- no application role can assume any other role (`pg_has_role` MEMBER/USAGE/SET, which also
  covers transitive chains); the only exception is PostgreSQL's implicit membership of the
  database owner in `pg_database_owner`;
- no persistent role-specific settings (`ALTER ROLE … SET`, global or per database);
- the connected database is owned by `oscal_owner`.

The check runs on every new connection of every role engine (`create_role_engine`), in
`assert_connection_role` (Alembic, `apply-privileges`), and at the end of bootstrap. Every
pool checkout re-verifies `current_user`/`session_user` and replaces a drifted connection.
Role changes made by a trusted administrator after a connection was validated are not
detected on that already-pooled connection; dispose the engines (restart) after such changes.

## Operator steps

1. **Cluster-level bootstrap** (superuser, once per cluster/database):
   `DATABASE_ADMIN_URL=… OSCAL_OWNER_DB_PASSWORD=… OSCAL_RUNTIME_DB_PASSWORD=… OSCAL_PROVISIONER_DB_PASSWORD=… python -m app.persistence.database_roles bootstrap-roles`.
   Runs in **one transaction** (bounded `lock_timeout` and connect timeout). It requires a
   superuser that is not an application role and then:
   - **refuses without any change** if `public` contains objects (relations, routines,
     types, operators, collations, conversions, operator classes/families, text-search
     objects, statistics, extensions) not owned by `oscal_owner` — ownership transfer of an
     existing installation is part of the coordinated installation (ADR 0029 13);
   - **refuses without any change** if an external role is a member of an application role
     or holds role grants made by an application role (third-party access is never revoked
     silently; the error names the memberships);
   - creates or normalizes the roles (distinct passwords, ≥16 characters) and their
     attributes, revokes every membership held by an application role (`CASCADE`), resets
     persistent role settings (`ALTER ROLE … RESET ALL`, global and per database), and makes
     `oscal_owner` the owner of the database and the `public` schema;
   - verifies the role contract before commit; any failure rolls back everything.

   Passwords are never sent in plaintext: the client computes a SCRAM-SHA-256 verifier with
   libpq (`PQencryptPasswordConn`, via psycopg) and only the verifier appears in
   `CREATE/ALTER ROLE … PASSWORD`. Error output is redacted (URL passwords, configured
   secrets, SQL/parameter echoes; database errors are reported by SQLSTATE only). The
   verifier is still a credential-equivalent for offline guessing; keep statement logging
   disabled during bootstrap anyway. Recovery after a refused or failed run: resolve the
   reported condition and rerun; no partial state is left.
2. **Migrations** as owner: `MIGRATION_DATABASE_URL=<oscal_owner URL> alembic -c alembic.ini upgrade head`.
   Alembic asserts the effective role is `oscal_owner` when `MIGRATION_DATABASE_URL` is used,
   and refuses to migrate as `oscal_runtime`/`oscal_provisioner` in every mode. Without
   `MIGRATION_DATABASE_URL` the legacy single-credential URL is used (transitional, logged).
3. **Privileges** as owner: `MIGRATION_DATABASE_URL=… python -m app.persistence.database_roles apply-privileges`.
   Idempotent; one transaction; rolled back completely on any failure. Fails before changing
   anything if the role contract is violated, any object in `public` is not owner-owned,
   any table is unclassified or missing from `RUNTIME_TABLE_ACCESS`, a sequence, view or
   other non-table relation exists (none exist today; all keys are UUIDs), any column of an
   UPDATE-capable table is unclassified/stale/doubly classified, a manifest requests
   table-wide UPDATE, or any ACL entry names a grantee or grantor outside `PUBLIC` and the
   three application roles (reported, never revoked). It then revokes everything from
   `PUBLIC` and the business roles (`CASCADE`, including column ACLs, grant options,
   `MAINTAIN`, database `CREATE`/`TEMPORARY`, schema `CREATE`, routine `EXECUTE`, and
   `oscal_owner`'s **global** and schema default privileges), grants the manifest, and
   compares the resulting ACLs exactly with the expected set (postcondition). New migrations
   must classify their tables and every column of UPDATE-capable tables, then rerun this step.

Owner and provisioner credentials must never be placed in the shared `.env` (loaded by the
API and BFF). `app.config.Settings` deliberately has no owner/provisioner settings.

## Effective privilege contract

Database: `PUBLIC` has no CONNECT/TEMPORARY/CREATE; runtime and provisioner have CONNECT only
(no TEMPORARY, so `pg_temp` cannot shadow objects used by trigger functions).
Schema `public`: `PUBLIC` has nothing; runtime and provisioner have USAGE, never CREATE.
Routines in `public`: no EXECUTE for `PUBLIC`, runtime or provisioner (trigger functions do
not need EXECUTE to fire). Default privileges of `oscal_owner`: no EXECUTE for `PUBLIC` on new
routines; no table, sequence or routine privileges for the business roles on new objects.
No privilege is granted WITH GRANT OPTION. TRUNCATE, REFERENCES, TRIGGER and MAINTAIN are
never granted. **No table-wide UPDATE is granted**; runtime UPDATE is column-level only, and
every column of an UPDATE-capable table is explicitly classified as updatable or protected
(identity, tenant/organization scope, references and pins, creator, creation time,
provenance).

**SECURITY DEFINER functions (29.1b).** Exactly the five revision-lock trigger functions
`lock_profile_import_revision`, `lock_implementation_revision`,
`lock_mapping_member_revision`, `lock_component_definition_source_revision` and
`lock_system_security_plan_revision` are `SECURITY DEFINER`, owned by `oscal_owner`, with the
fixed `search_path = public, pg_temp` (migration `b7e3d9a1c5f2`). They lock the referenced
`catalog_revisions` row `FOR UPDATE` with owner rights, so a runtime INSERT that references a
revision still serializes against concurrent revision changes (including writers that do
not take the gate) while the runtime role needs no UPDATE privilege on `catalog_revisions`.
Their bodies are unchanged; nobody (not `PUBLIC`, runtime or provisioner) has EXECUTE — they
run only as triggers. Requirements for these and any future definer function: owned by
`oscal_owner`, fixed `search_path` ending in `pg_temp` and no EXECUTE grant (enforced by
`tests/test_database_roles_hardening.py`); no dynamic SQL built from row data (review rule).

| Table | Runtime | Provisioner |
|---|---|---|
| `alembic_version` | none | none |
| `tenants`, `tenant_memberships`, `organizations` | SELECT | none |
| `user_identities` | SELECT; INSERT(id, issuer, subject, display_name, email, created_at, updated_at); UPDATE(display_name, email, updated_at). `actor_kind`, `identity_assurance` are protected (server defaults `human`/`unattested`); CHECKs and an immutability trigger apply to all roles (29.1c1) | none |
| `demo_seed_runs` | SELECT, INSERT | none |
| `catalogs`, `catalog_revisions` | SELECT, INSERT (no UPDATE; cannot be row-locked by runtime — 29.1b) | none |
| `catalog_group_indexes`, `catalog_control_indexes` | SELECT, INSERT | none |
| `profiles` | SELECT, INSERT; UPDATE(title, document, updated_at, concurrency_version) | none |
| `profile_imports` | SELECT, INSERT; UPDATE(position, active) | none |
| `mapping_collections`, `component_definitions` | SELECT, INSERT, DELETE; UPDATE(document, updated_by, updated_at, concurrency_version) | none |
| `system_journal_heads`, `participation_events` | none (owner-only; 29.1c4a including corrections `c6d4a8e2f0b1` and `e8b2f4c6d0a3`, see [participation-journal.md](participation-journal.md)) | none |
| `control_implementations` | SELECT; INSERT on every column except `provenance_complete`, `system_id` and `system_component_id` (29.1c4a; PO decision B: created unbound); UPDATE(description, status, evidence_references, oscal_implementation_status, oscal_status_explanation, system_id¹, system_component_id¹, updated_by, updated_at, concurrency_version) | none |
| `information_systems` | SELECT, INSERT; UPDATE(name, description, system_boundary, system_ids, information_types, operational_status, status_remarks, security_sensitivity_level, updated_by, updated_at, concurrency_version) | none |
| `system_components` | SELECT, INSERT; UPDATE(component, updated_by, updated_at, concurrency_version) | none |
| `system_security_plans` | SELECT, INSERT; UPDATE(title, control_implementation_description, updated_by, updated_at, concurrency_version) | none |
| `assessment_plans` | SELECT, INSERT; UPDATE(title, description, working_data, updated_by, updated_at, concurrency_version) | none |
| `assessment_results` | SELECT, INSERT; UPDATE(title, description, working_data, updated_by, updated_at, concurrency_version); source provenance, plan/SSP pins protected | none |
| `mapping_members`, `component_definition_components`, `component_definition_sources` | SELECT, INSERT, DELETE | none |
| `implementation_responsibilities` | SELECT; INSERT(id, tenant_id, implementation_id, kind, user_id, role); UPDATE(removed_at); no DELETE (29.1c3, see [responsibility-assignments.md](responsibility-assignments.md)) | none |
| `system_security_plan_implementations` | SELECT, INSERT, DELETE (no UPDATE; cannot be row-locked by runtime — 29.1b) | none |
| `system_security_plan_versions`, `assessment_plan_versions`, `assessment_result_versions`, `component_definition_snapshots` | SELECT, INSERT (no UPDATE/DELETE, cannot be row-locked; immutability triggers unchanged) | none |

¹ The current SSP association binds an implementation to a system/component by updating
these columns (NULL → value). Since 29.1c2 the trigger `trg_implementation_binding_write_once`
enforces the ADR 0029 §9.5 write-once rule for every role (no substitution, no clearing); see
[relational-integrity.md](relational-integrity.md). Existing triggers continue to protect
implementation identity. Since 29.1c4a (PO decision B) these columns are UPDATE-only for the
runtime: they are not insertable (even an explicit NULL is refused), the ORM omits them
from INSERT (`FetchedValue`), and `trg_implementation_created_unbound` rejects a bound INSERT
for every role, including the owner. Privilege reconciliation never restores the INSERT
privilege.

The allowlists were derived from the actual UPDATE statements of the application (statement
log of the full separate-role suite plus code inventory), not from schema subtraction. The
source of truth is `RUNTIME_TABLE_ACCESS` in `apps/api/app/persistence/database_roles.py`.
`tests/test_database_roles.py` compares it with effective privileges; additionally
`tests/test_database_roles_hardening.py` asserts denial (SQLSTATE 42501) of every protected
column and of an independently hard-coded list of critical columns, and
`tests/test_database_roles_runtime_workflows.py` runs representative workflows (Profiles,
Mappings, Component Definitions, Implementations, Systems/Components, SSP association and
publication, AP/AR incl. native AR import) entirely through the runtime credential.

## Resolved in 29.1b

- The transitional lock-only UPDATE privileges (`catalogs.updated_at`,
  `catalog_revisions.updated_at`, `system_security_plan_implementations.created_at`) are
  removed (TB-ADR29-02). The application no longer row-locks these tables: cooperating writers
  are serialized by the installation gate, revision references are protected by the
  owner-rights revision-lock triggers above, SSP associations are serialized by the gate and
  the locked SSP row, and validation/Compliance Explorer reads are lock-free snapshot reads.
  Runtime `FOR UPDATE`/`FOR NO KEY UPDATE`/`FOR SHARE`/`FOR KEY SHARE` on these tables is
  denied (42501, asserted by test).
- The Compose seed's secondary advisory key `5506136920904621` is removed; the seed runs as one
  gated batch command on the single installation gate key.

## Changed in 29.1c1

- `user_identities.actor_kind` and `.identity_assurance` (migration `c8d1e4f7a2b9`) are
  protected columns: the runtime can neither insert nor update them (42501), so it cannot
  create technical identities or set assurance. The provisioner manifest remains empty; no
  role gains UPDATE on identities. Reserved-issuer and technical-assurance CHECKs (23514) and
  the `trg_user_identity_keys_immutable` trigger (keys and kind immutable) hold for every
  role including the owner. Evidence: `tests/test_actor_identity_postgres.py`,
  `tests/test_database_roles_hardening.py` (critical columns), `tests/test_database_roles.py`
  (manifest vs. effective privileges).
- The actor context uses only `set_config(..., true)` custom settings, which need no grant.

## Changed in 29.1c2

- New columns `assessment_plans.assessment_type` and `assessment_plan_versions.assessment_type`
  (migration `d9e2a6b4c1f8`). Runtime keeps table-wide INSERT on both tables (the pre-activation
  AP service must write the type explicitly; there is no default); the plan column is a
  protected column (runtime UPDATE → 42501), the version table has no UPDATE at all. No role
  gains UPDATE; the provisioner manifest remains empty.
- New trigger functions `protect_implementation_binding`, `protect_system_security_plan_context`,
  `protect_assessment_plan_type`, `protect_assessment_result_origin` are owner-owned,
  `SECURITY INVOKER`, have `search_path = pg_catalog, pg_temp`, read no tables and are not
  executable by PUBLIC, runtime or provisioner. They apply to every role including the owner.
- Composite foreign keys and their parent unique keys are listed in
  [relational-integrity.md](relational-integrity.md). Evidence:
  `tests/test_relational_integrity_postgres.py`, `tests/test_database_roles_hardening.py`
  (critical columns incl. `assessment_type`, `source_document_uuid`),
  `tests/test_database_roles.py` (manifest vs. effective privileges, head `d9e2a6b4c1f8`).

## Remaining privilege dependencies

| Dependency | Evidence | Assigned to |
|---|---|---|
| Administrative CLI commands (`create-tenant`, `bootstrap-admin`, `bootstrap-demo`) use the application `DATABASE_URL`; under separated credentials they fail closed (runtime has no tenant/membership INSERT). They run as gated batch commands with bounded retries (29.1b). | `app/cli.py` | Package 2 (separate administrative job/credential) |
| `infrastructure/docker/seed-demo-catalog.py` creates `compose_demo_seeds` at runtime (needs schema CREATE, i.e. the owner/superuser credential). It now runs as one gated batch command (29.1b). | script | Package 2 (Compose jobs) |
| Compose still connects API, seeds and migrations as the cluster superuser (`POSTGRES_USER`); no role bootstrap; shared credential volume. | `compose.yaml` | Package 2 activation; §13 cut-over |
| Ownership transfer of existing installations (`REASSIGN`/per-object), old credential withdrawal. | — | Package 2/5 (§13 rehearsal) |
| Runtime can change its own password (standard PostgreSQL behaviour). | — | Operational control; documented |
| Verification that bootstrap targets the intended installation database (beyond `_test` naming in tests and DB ownership in the contract). No authoritative expected-database source exists yet. | — | Package 2 activation |
| Role changes after a pooled connection was validated are only detected on new connections (checkout re-checks identity only). | `create_role_engine` | Operational: restart after role changes |
| Runtime table-wide INSERT on `assessment_plans` can write any closed `assessment_type` value through raw SQL; supported entry points write only `legacy_unclassified` pre-activation. The §4 activation trigger (reject NULL/legacy, gate `independence_claimed`) is not installed yet. | `test_relational_integrity_postgres.py` | Package 2 activation blocker (TB-ADR29-10, mandatory) |
| Most existing integration tests still use the transitional `TEST_DATABASE_URL` fixtures; in separate-role mode these are verified to run as `oscal_owner`, so they are owner evidence only. Runtime evidence comes from the `database_roles` tests, the runtime workflow tests and the 29.1b command-boundary tests (`test_command_boundary.py`, `test_command_contract_hardening.py`), the 29.1c1 identity/actor-context tests (`test_actor_identity_postgres.py`, `test_actor_context.py`) and the 29.1c2 relational-integrity tests (`test_relational_integrity_postgres.py`). | `conftest.py` | Later milestones (TB-ADR29-06, partially addressed in 29.1b, 29.1c1 and 29.1c2) |
