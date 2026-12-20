# Relational integrity of the SSP/AP/AR chain (ADR 0029 §4, §9.1–§9.6; milestone 29.1c2)

## OSCAL relationships versus persistence enforcement

OSCAL defines the document relationships: an SSP `import-profile`, an Assessment Plan
`import-ssp` and Assessment Results `import-ap`. Collaborative OSCAL keeps these references
exactly as they are serialized today (hrefs to the exact published version export) and keeps
OSCAL parsing, Trestle integration and official schema validation behind `packages/oscal`.

Milestone 29.1c2 adds no OSCAL property, no new document reference and no reserialization. It
only makes the *relational* metadata that the application stores next to each document a
consistent, tenant-qualified, version-specific chain, enforced by PostgreSQL for every role.
Internal IDs, immutable application snapshots and OSCAL document UUIDs / `metadata.version`
remain distinct; none of them is used as an optimistic-concurrency token (ADR 0022).

## Reference chain

```text
information_systems (tenant, id)
  └─ system_security_plans (tenant, id, system_id, catalog_id, revision_id)
       └─ system_security_plan_versions (tenant, id, ssp_id, catalog_id, revision_id)   §9.1
            └─ assessment_plans (tenant, id, system_id, ssp_id, ssp_version_id, assessment_type)  §9.1
                 └─ assessment_plan_versions (tenant, id, ap_id, ssp_version_id, assessment_type) §9.2
                      └─ assessment_results (tenant, id, system_id, ap_id, ap_version_id)          §9.3
                           └─ assessment_result_versions (tenant, id, ar_id, ap_version_id)        §9.4
```

| Child → parent | Composite FK | Parent key (non-partial, non-deferrable) |
|---|---|---|
| SSP version (tenant, ssp, catalog, revision) → SSP baseline | `fk_system_security_plan_versions_plan_baseline` | `uq_system_security_plans_baseline` (new) |
| AP (tenant, ssp, system) → SSP | `fk_assessment_plans_ssp_system` | `uq_system_security_plans_system` (new) |
| AP (tenant, ssp_version, ssp) → SSP version | `fk_assessment_plans_ssp_version_pin` | `uq_system_security_plan_versions_identity` (existing, reused) |
| AP version (tenant, ap, ssp_version, type) → AP | `fk_assessment_plan_versions_plan_pin` | `uq_assessment_plans_version_pin` (new) |
| AR (tenant, ap, system) → AP | `fk_assessment_results_plan_system` | `uq_assessment_plans_system` (new) |
| AR (tenant, ap_version, ap) → AP version | `fk_assessment_results_plan_version_pin` | `uq_assessment_plan_versions_identity` (existing, reused) |
| AR version (tenant, ar, ap_version) → AR | `fk_assessment_result_versions_result_pin` | `uq_assessment_results_plan_version` (new) |

All new FKs are `MATCH SIMPLE` over NOT NULL columns (so they are always checked),
`ON DELETE RESTRICT`, `ON UPDATE NO ACTION`, immediate and validated. Every key starts with
`tenant_id`, so a cross-tenant reference is a missing parent. The previous single-column
tenant-qualified FKs remain unchanged. Crossed references whose individual objects all exist
(System B with SSP A, SSP version B1 under SSP A, AP version pinned to SSP version A2 while the
AP is pinned to A1, AR on AP A with AP version B1, AR version with another AP version of the same
AP) are rejected.

Context immutability: the existing AP and AR context triggers keep pins stable; the new
`trg_system_security_plan_context_immutable` keeps SSP id, tenant, System and baseline stable
for every role. Independently of the triggers, `ON UPDATE NO ACTION` keeps any referenced
parent key from moving while children exist (asserted with the triggers disabled in a
rolled-back owner transaction).

Existing guarantees that remain unchanged: implementation tenant/System/component FKs and
`ck_implementation_component_requires_system`, the SSP association FKs to the implementation
binding and SSP context, ADR 0017 baseline/organization service checks, revision-lock triggers
and the immutability triggers of published SSP/AP/AR versions.

## Write-once implementation binding (§9.5, TB-ADR29-03)

`control_implementations.system_id` and `.system_component_id` are durable binding decisions.
`trg_implementation_binding_write_once` (BEFORE UPDATE, all roles) permits per column only
NULL → NULL, NULL → value and A → A; A → B and A → NULL raise `check_violation`. Component
without System (`ck_implementation_component_requires_system`), a component of another System
(`fk_implementations_system_component`) and a System of another tenant
(`fk_implementations_system`) remain rejected by the existing constraints. A later component
binding within the bound System is permitted. Removing an SSP association deletes only the
association row, so the binding survives detach and a compatible reattach; attaching to an SSP
of another System is rejected by the service (`system_mismatch`) and could not be persisted.
Runtime keeps the narrow column UPDATE privilege needed for the legitimate first binding.

**Unbound creation (29.1c4a, PO decision B, migration `c6d4a8e2f0b1`):** every implementation
is created with `system_id` and `system_component_id` NULL. `trg_implementation_created_unbound`
(BEFORE INSERT, all roles including the owner) rejects a populated System and/or component,
and the runtime has no INSERT privilege on either column. The NULL → value UPDATE above is
therefore the single, unambiguous first-binding transition; all UPDATE rules of this section
are unchanged and existing bindings are not touched.

The binding is the stable routing key for future participation routing (ADR 0029 §7): once an
implementation is bound, its System never changes, so later journal events can be attributed
to exactly one System head. No journal or participation history is written in this milestone
(the journal schema follows in 29.1c4a without capture; see
[participation-journal.md](participation-journal.md); its correction `c6d4a8e2f0b1` adds the
parent key `uq_assessment_results_system (tenant_id, id, system_id)` for System-scoped
Assessment Result references).

## Assessment type (§4, §9.6, §11)

`assessment_plans.assessment_type` and `assessment_plan_versions.assessment_type` are NOT NULL
with the closed CHECK `self_assessment | independence_claimed | legacy_unclassified` and **no
column default**. `trg_assessment_plan_type_immutable` rejects any change of a plan's type; the
version table is already immutable. A version inherits the type through
`fk_assessment_plan_versions_plan_pin` (which also carries the exact SSP-version pin), and an AR
derives its type from its exact pinned AP version (`fk_assessment_results_plan_version_pin`);
the AR has no independent, caller-selectable type column. The type is not an OSCAL property in
this milestone and is not exposed by REST, CLI or UI.

**Pre-activation transition (PO decision A, 29.1c2).** Until the Package 2 coordinated
activation, the Assessment Plan service writes `legacy_unclassified` explicitly and
server-side (`PRE_ACTIVATION_ASSESSMENT_TYPE`); it is never `self_assessment` and never chosen
by a caller. Publications of a legacy AP copy the legacy type. Every AP existing at activation
is therefore legacy (§13.3). Package 2 installs the §4 trigger that rejects NULL/legacy inserts
after activation and switches the writer to `self_assessment`; `independence_claimed` stays
unreachable from application entry points until Package 4 (TB-ADR29-10). Until then the
runtime's table-wide INSERT could store any closed value through raw SQL; supported writers do
not.

## AR import provenance (§9.4, ADR 0023)

`trg_assessment_result_origin_immutable` makes `source_document_uuid`, `source_content_sha256`,
`source_provenance` (source UUID, title, result UUID, metadata version/last-modified,
`submitted_by`, `submitted_at`), `created_by`, `created_at`, `id` and `tenant_id` of an AR
immutable for every role: provenance cannot be replaced, removed, partially changed or added to
a native AR. The ADR 0023 partial unique index `uq_assessment_results_source_document_uuid`,
the completeness/format CHECKs, replay, conflict detection and the uniqueness-race recovery are
unchanged. Runtime already lacked UPDATE on these columns (42501).

## Migration `d9e2a6b4c1f8` and preflight

Prerequisites: run as the owner under the maintenance fence (ADR 0029 §13.1), after a verified
backup, from head `c8d1e4f7a2b9`. The migration locks the ten affected tables in
`SHARE ROW EXCLUSIVE` mode and runs a deterministic preflight before any DDL:

- *schema* findings: missing reused keys/constraints/triggers, or objects of this migration that
  already exist (unexpected partial state);
- *data* findings: SSP without System, SSP-version baseline mismatch, crossed or cross-tenant
  AP/SSP, AP/SSP-version, AP-version, AR/AP, AR/AP-version and AR-version references, invalid
  System/component bindings, association/binding mismatches, organization-scope mismatches and
  incomplete or malformed import provenance. The provenance check is exactly the persisted
  ADR 0023 contract (all-or-nothing completeness, digest format); the JSON content of
  `source_provenance` (for example `submitted_by` versus `created_by`) is not interpreted and
  never blocks the upgrade, because ADR 0023 defines no such persisted invariant.

Each finding names the code, table, count and up to 20 record IDs, never document content. Any
finding aborts the upgrade inside the Alembic transaction; nothing is repaired, deleted, merged,
inferred or fabricated. Resolve findings explicitly and rerun.

Existing APs and versions are classified `legacy_unclassified` by a catalog-only fast default
that is dropped in the same transaction: no row is rewritten and no row trigger fires. Stored
SSP/AP/AR JSON, digests, UUIDs, publishers and timestamps are unchanged; tests compare
`canonical_json_sha256` of every stored document and fingerprints of every pre-existing column
before and after the upgrade.

Downgrade is a pre-release rehearsal tool only. It refuses while any AP is classified other
than `legacy_unclassified`; otherwise it drops the added triggers, functions, FKs, keys and
columns without changing historical values. After live writes resume, recovery follows §13.5
(restore and explicit data-loss decision), never a downgrade to unprotected writers.

## Deferred

Activation trigger and `self_assessment` writer (Package 2), OSCAL `assessment-type` property and
type-aware import/export (Package 3), `independence_claimed` creation and AR-version
determinations (§9.9, Package 4), participation journal, coverage and grants (later milestones).

## Acceptance

Milestone 29.1c2 was accepted by the PO. Final acceptance evidence: full separate-role suite
(`uv run --locked pytest -q -ra --require-database-roles -p no:cacheprovider`) with
1142 passed, 0 failed, 0 skipped. PO decisions: `submitted_by = created_by` is not a business
invariant (the fields have distinct semantic purposes); the ADR 0023 provenance contract is
preserved unchanged; TB-ADR29-03 is closed; TB-ADR29-06 remains open; TB-ADR29-09 and
TB-ADR29-10 remain mandatory Package 2 requirements, TB-ADR29-10 blocking activation.
