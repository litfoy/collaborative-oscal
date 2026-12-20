# Participation journal foundation (ADR 0029 §7, §8, §9, §11, §13; milestone 29.1c4a)

Status: **schema and coverage foundation only. Not activated. Not yet accepted.** Migration
`f3b8c2d6a9e4` creates the System-scoped journal heads, the participation-event schema and the
implementation provenance marker; the forward correction `c6d4a8e2f0b1` (review findings
F-01–F-03 and association identity) completes the structural event integrity and implements
the two approved Product Owner decisions (A: unique changed columns; B: unbound
implementation creation); the forward correction `e8b2f4c6d0a3` orders association facts
by System journal position instead of `occurred_at`. **No production
code path captures participation events in 29.1c4a**, no coverage becomes `complete`, and no
event position is allocated. No claim is made that ADR 0029 capture, participation
evaluation or personal SoD is implemented. Milestone boundaries: see
[Deferred responsibilities](#deferred-responsibilities).

## Objects

| Object | Purpose |
|---|---|
| `system_journal_heads(tenant_id, system_id, last_position, coverage_origin)` | One head per System, PK `(tenant_id, system_id)`, FK `(tenant_id, system_id) → information_systems(tenant_id, id)` (RESTRICT). `coverage_origin ∈ {legacy_gap, complete}`; `last_position >= 0`. |
| `participation_events` | Append-only event schema (see "Event shape"). No rows exist in 29.1c4a. |
| `control_implementations.provenance_complete boolean NOT NULL DEFAULT false` | Implementation provenance completeness (ADR 0029 §7). |
| `uq_user_identities_id_actor_kind`, `uq_implementation_responsibilities_event_identity`, `uq_assessment_results_system` | Unique keys that serve only as FK targets (actor kind; assignment identity; AR within its System). |

### Database functions and triggers

Every function is owned by `oscal_owner`, uses `search_path = pg_catalog, pg_temp`, references
application tables qualified with the migration's target schema, contains no dynamic SQL and
has no `PUBLIC` (or business-role) EXECUTE. Only the head initializer needs owner rights.

| Function (security) | Installed trigger(s) | Diagnostic identifiers raised (`CONSTRAINT = …`) |
|---|---|---|
| `initialize_system_journal_head` (**SECURITY DEFINER**) | `trg_system_journal_head_initialize` (AFTER INSERT ON `information_systems`) | — (a failing head insert aborts the System insert) |
| `protect_system_journal_head` (SECURITY INVOKER) | `trg_system_journal_head_protect` (BEFORE INSERT/UPDATE/DELETE), `trg_system_journal_head_no_truncate` | `trg_system_journal_head_pre_activation`, `trg_system_journal_head_immutable`, `trg_system_journal_head_retained` |
| `require_system_journal_head` (SECURITY INVOKER) | constraint trigger `trg_system_journal_head_required` (AFTER DELETE, deferred) | `trg_system_journal_head_required` |
| `protect_participation_event` (SECURITY INVOKER) | `trg_participation_event_protect` (BEFORE INSERT/UPDATE/DELETE), `trg_participation_event_no_truncate` | `trg_participation_event_append_only`, `trg_participation_event_routing`, `trg_participation_event_binding_coverage`, `trg_participation_event_assignment` |
| `verify_participation_association` (SECURITY INVOKER) | `trg_participation_event_association` (AFTER INSERT, `WHEN event_category = 'association'`) | `trg_participation_event_association` |
| `protect_implementation_provenance` (SECURITY INVOKER) | `trg_implementation_provenance` (BEFORE INSERT/UPDATE ON `control_implementations`) | `trg_implementation_provenance` |
| `protect_implementation_created_unbound` (SECURITY INVOKER) | `trg_implementation_created_unbound` (BEFORE INSERT ON `control_implementations`) | `trg_implementation_created_unbound` |

Diagnostic identifiers are the `constraint_name` of the raised error. Except where they equal
an installed trigger name (`trg_system_journal_head_required`, `trg_implementation_provenance`,
`trg_participation_event_association`, `trg_implementation_created_unbound`) they are **not**
database objects. The event guards
are deliberately SECURITY INVOKER (least privilege): only the owner can insert events today
and can read the referenced tables; future capture (29.1c4b/Package 2) runs as owner-defined
code.

### Pre-activation invariants (enforced for every role, including the owner)

- Every System has exactly one head, created in the **same transaction** by
  `trg_system_journal_head_initialize`. A rollback of the creating transaction or savepoint
  removes both; a failing initialization aborts the System insert. No System token changes.
- `trg_system_journal_head_required` rejects at commit any System without head (also via
  `SET CONSTRAINTS … IMMEDIATE`). A head can only be removed together with its System in the
  same transaction, and only while it is an empty `legacy_gap` head at position 0 with no
  events (FK RESTRICT).
- Heads: identity and `coverage_origin` are immutable; `last_position` cannot change and a
  `complete` head cannot be created; no TRUNCATE.
- Events: append-only (no UPDATE, DELETE or TRUNCATE); `occurred_at` is replaced by
  `clock_timestamp()` on insert.
- `provenance_complete` cannot be inserted or updated to `true`; the runtime has **no**
  INSERT/UPDATE privilege on the column (column-level INSERT grant on
  `control_implementations`).

These guards are intentionally strict. 29.1c4b/Package 2 must replace them atomically with
authorized allocation and transition paths; they are not a business rule.

## Event shape

Database-enforced, independent of any future writer. All references are composite with
`tenant_id`.

### Subject, category and operation matrix

| `event_category` | `subject_type` | `operation` | Routing (`system_id`, `system_position`) | Event-specific attributes |
|---|---|---|---|---|
| `content` | `information_system` | insert, update, delete | required; `system_id = subject_id` | `changed_columns` |
| `content` | `system_component` | insert, update, delete | required | `system_component_id = subject_id`; FK `(tenant, System, component) → system_components` |
| `content` | `control_implementation` | insert, update, delete | equals the durable binding: required when bound, both NULL while unbound | `implementation_id = subject_id`; `changed_columns` |
| `content` | `system_security_plan` | insert, update, delete | required | `system_security_plan_id = subject_id`; FK `(tenant, SSP, System)` |
| `content` | `assessment_plan` | insert, update, delete | required | `assessment_plan_id = subject_id`; FK `(tenant, AP, System) → assessment_plans` |
| `content` | `assessment_result` | insert, update, delete | required | `assessment_result_id = subject_id`; FK `(tenant, AR, System) → assessment_results` |
| `first_binding` | `control_implementation` | update | **always required** (System and position `>= 1`) and equal to the durable binding | `implementation_id = subject_id`; `binding_coverage` |
| `responsibility` | `implementation_responsibility` | insert (`created`), update (`confirmed`, `declined`, `removed`) | equals the implementation binding (NULL while unbound) | assignment FK `(tenant, id, implementation, kind, role)`; assignee equals the assignment's assignee; decision states |
| `association` | `system_security_plan_implementation` | insert (attach), delete (detach) | required | `implementation_id` (routed as above); `system_security_plan_id` with FK `(tenant, SSP, System)` |

Each typed reference (`implementation_id`, `system_security_plan_id`, `system_component_id`,
`assessment_plan_id`, `assessment_result_id`, `responsibility_id`) is NULL for every subject
type not listed for it above. `system_id`/`system_position` are both set (position `>= 1`) or
both NULL; positions are unique per System; heads are reached via FK `(tenant_id, system_id)`.

Content `delete` facts are structurally representable, but every typed subject FK is
`RESTRICT`: a subject with journal facts cannot be physically deleted. This matches ADR 0029
§7 (unsupported protected deletes are disallowed); Systems, components, implementations,
SSPs, APs and ARs have no supported physical deletion. SSP associations are deliberately
**not** referenced by FK because detach physically deletes them.

### Attribute rules

- **Changed columns** (`ck_participation_events_changed_columns`): required for `content`,
  NULL otherwise. A one-dimensional, 1-based array without NULL elements in which **every
  element individually** matches `[a-z][a-z0-9_]*` (no separators, whitespace, line breaks
  or other characters); bookkeeping columns `updated_at`, `updated_by` and
  `concurrency_version` are never listed; `update` requires at least one element,
  `insert`/`delete` may be empty. **PO decision A:** `changed_columns` is a *set* of changed
  business attributes — each identifier occurs at most once; any order is accepted (no
  sorting requirement). Duplicates are rejected by the CHECK, never removed or normalized.
  The uniqueness term needs no helper routine (so no EXECUTE privilege for business roles):
  because every element is already a separator-free identifier, a token repeated in the
  comma-delimited form (`',' || array_to_string(changed_columns, ',') || ','` matching
  `,([a-z][a-z0-9_]*),(.*,)?\1,`) is exactly a duplicate element; prefix- or suffix-sharing
  identifiers (`status`, `status_reason`) are distinct. The exhaustive per-table
  content-column classification is a capture obligation.
- **Operation label** (`ck_participation_events_operation_label`): `varchar(128)` matching
  `^[a-z][a-z0-9_]*([.:][a-z][a-z0-9_]*)*$` — a single identifier or identifiers joined by
  `.` or `:`; identical to `OPERATION_LABEL_PATTERN` and `OPERATION_LABEL_MAX_LENGTH` (128)
  in `app/persistence/actor_context.py`. No free text.
- **Actor:** `(actor_id, actor_kind)` references `user_identities(id, actor_kind)`.
- **First binding:** System, position, implementation and coverage are mandatory; the route
  must equal the durable binding (`trg_participation_event_routing`), so no first binding can
  be recorded for an unbound implementation; `binding_coverage` is `complete` only if the
  implementation provenance is complete at write time, otherwise `gap`
  (`trg_participation_event_binding_coverage`).
- **Responsibility transitions:** `created` (role-only: no state; named: `pending` **or**
  `confirmed`), `confirmed`/`declined` (`pending` → state), `removed` (state unchanged). The
  schema only bounds what is *structurally representable*. The operational 29.1c3 rule is
  unchanged: before activation every named assignment is `pending`, including
  self-assignment (TB-ADR29-11), and no event is written. A `confirmed` creation fact is
  reserved for a future Package 2 authorized human self-assignment; how such facts count as
  participation is Package 4 evaluation. Authorization is never decided by the schema.
- **Association identity:** at most one attach and one detach per association identity
  (`uq_participation_events_association`). `trg_participation_event_association` (AFTER
  INSERT, after FK and CHECK evaluation) requires that an attach describes an existing
  association row exactly (tenant, ID, SSP, implementation, System — ADR 0029 §7 captures
  attach from NEW), that all facts of one identity agree on tenant, SSP, implementation and
  System, that nothing is attached after a recorded detach of the same identity (neither a
  reattachment nor a fabricated earlier attach), and that a detach is positioned after the
  recorded attach: `attach.system_position < detach.system_position`. Positions are
  compared only after the identity — and therefore the tenant-qualified System — agrees. A
  detach without a captured attach is valid (legacy associations; no fabricated attach).
- **Ordering authority:** the System-local journal position orders System-routed facts
  (ADR 0029 §7: gapless, commit order within a System; §10: cut-off through the head
  position). `occurred_at` is database-generated observation metadata
  (`clock_timestamp()`); facts may legitimately share a timestamp and clock adjustments may
  invert timestamps relative to positions, so no structural rule, preflight finding or
  verification orders facts by `occurred_at`. Serializing concurrent association
  mutations is 29.1c4b (TB-ADR29-12).

### First-binding cardinality

`uq_participation_events_first_binding` guarantees **at most one** first-binding fact per
implementation (structural uniqueness, 29.1c4a). It does **not** guarantee that a fact
**exists** for every binding transition: producing it atomically with the binding is 29.1c4b
mechanics; making it mandatory for every supported binding writer is Package 2 capture.
Existing (legacy) bindings keep no binding fact; none is fabricated.

## Coverage terminology

- **`coverage_origin`** (head, immutable): whether complete capture existed when the System
  was created. Every pre-activation System is `legacy_gap` forever.
- **Implementation provenance completeness** (`provenance_complete`, immutable): whether the
  implementation was created under active capture. Every pre-activation implementation is
  `false` forever.
- **Permanent historical binding gap:** a first-binding fact with `binding_coverage = 'gap'`
  (an incomplete implementation bound into a System), effective from its System position
  onward and never cleared.
- **Effective coverage at a historical cut-off** (Package 4): derived from the origin *and*
  every binding gap at or before the cut-off position. A System with
  `coverage_origin = complete` acquires an effective gap when an incomplete implementation is
  bound into it; its origin stays `complete`.

## Migrations

`f3b8c2d6a9e4` locks the affected tables (`SHARE ROW EXCLUSIVE`), runs a read-only preflight
and aborts with deterministic findings (sorted, IDs listed, no repair) on schema drift
(missing or disabled 29.1c2/29.1c3 prerequisites, pre-existing journal objects) and on
business data: implementation/association routing inconsistencies and assignment decisions
that cannot exist before activation. Classification is **derived**: every existing System
gets a `legacy_gap` head at position 0; every implementation keeps
`provenance_complete = false`. No event is backfilled and no business row is updated
(verified by `xmin` and full-row fingerprints).

`c6d4a8e2f0b1` is a forward correction (the foundation is not rewritten because its
deployment status outside disposable databases could not be established). It replaces
`ck_participation_events_binding` and `ck_participation_events_changed_columns` (including
decision A), adds the typed subject references with CHECKs and FKs,
`uq_assessment_results_system`, the association verification and
`trg_implementation_created_unbound` (decision B). Its preflight reports schema drift and
existing events violating the new rules (`first_binding_unrouted`,
`changed_columns_malformed`, `changed_columns_duplicate`,
`subject_without_typed_reference`, `association_identity_inconsistent`; event IDs) and
aborts without repair or deduplication (events are append-only). Existing bound
implementations, OSCAL documents and concurrency tokens are unchanged (verified by
`xmin`/fingerprints).

The PO decisions were integrated into `c6d4a8e2f0b1` rather than a further revision because
that revision was verifiably applied only to disposable test databases: the persistent demo
database was confirmed at `a7c3e9f1b5d2` (29.1c3) on 2026-12-20, and the local demo image that
had been built with the earlier `c6d4a8e2f0b1` content was rebuilt so that no artifact carries
a divergent definition under the same revision ID.

`e8b2f4c6d0a3` (head) is a forward correction of `c6d4a8e2f0b1`, which has since been
published (committed and pushed) and is therefore not rewritten. Independent architecture
review: association ordering. It replaces only `verify_participation_association`
(`CREATE OR REPLACE`; owner, ACL, SECURITY INVOKER, trigger and WHEN clause unchanged) with
the position rule above. Preflight: the function must still be the exact `c6d4a8e2f0b1`
definition with its trigger enabled (schema), and no recorded pair may violate the position
order (`association_detach_not_after_attach`, both event IDs; never repaired). Residual: the
published `c6d4a8e2f0b1` preflight still compares `occurred_at` for association facts recorded
at `f3b8c2d6a9e4`; such facts cannot be produced operationally (no writer before
activation). A blocked database is resolved explicitly, never by repair. Its downgrade restores
the exact `c6d4a8e2f0b1` function (refused on drift) and keeps all events; only a
structural guarantee is removed.

Downgrades refuse (and change nothing) while journal evidence exists: `c6d4a8e2f0b1` with any
participation event; `f3b8c2d6a9e4` with events, an allocated position, a `complete` head or
complete provenance. Otherwise each restores the exact previous schema (catalog-compared in
tests). Pre-release rehearsal tool only (ADR 0029 §13.5).

## Privileges

`system_journal_heads` and `participation_events` are owned by `oscal_owner`; `PUBLIC`,
`oscal_runtime` and `oscal_provisioner` have no privilege (not even SELECT).
`uq_assessment_results_system` changes no grant.

## Unbound implementation creation (review finding F-06, PO decision B)

**Decision:** every newly created control implementation is unbound (`system_id IS NULL`
and `system_component_id IS NULL`), before and after the future ADR 0029 activation. The
supported lifecycle is: create unbound → ordinary implementation work → exactly one explicit
first System binding (`SystemSecurityPlanService.associate_implementation`) → the binding is
durable (write-once, 29.1c2; SSP detach never clears it).

**Rationale:** with creation always unbound, the NULL→value UPDATE is the single,
unambiguous first-binding transition. The future first-binding fact (29.1c4b mechanics,
Package 2 capture) therefore has exactly one place to be produced, and no implementation can
enter a System without that transition.

Defence in depth, verified separately:

| Layer | Effect |
|---|---|
| Runtime privileges | No INSERT on `system_id`, `system_component_id` (nor `provenance_complete`); even an explicit NULL is refused (`42501`). UPDATE on both binding columns is kept for the supported binding. Reconciliation (`apply_privileges`) never restores the INSERT privileges. |
| Trigger `trg_implementation_created_unbound` | BEFORE INSERT for every role including `oscal_owner`: a populated System and/or component is rejected (`23514`). UPDATE is untouched, so the 29.1c2 rules stay as they were: NULL→System, component completion; no substitution or clearing. |
| ORM mapping | `system_id`/`system_component_id` use `server_default=FetchedValue()` (no DDL default; the column default stays NULL), like `provenance_complete`: the ORM omits them from INSERT instead of rendering an explicit NULL and reads them back via `RETURNING`. `ImplementationService.create` remains the single creation service. |

Inventory (unchanged writers): `ImplementationService.create` (REST `implementation_routes`,
AI governance demo seed) already created implementations unbound. No CLI, Compose seed,
import or migration inserts implementations. The former initially bound owner fixture
(`test_compliance_explorer_api._insert_implementation`) now creates unbound and then
performs the binding as a separate versioned transition. Historical bindings are unchanged.

## Deferred responsibilities

| Milestone | Obligations |
|---|---|
| 29.1c4b | Transactional position allocation atomic with event insertion; restricted append mechanics; first-binding and coverage mechanics including correct unbound-to-bound routing; rollback/savepoint behavior; concurrency evidence; isolated verification of the production-grade mechanics. **Explicit obligation (PO-confirmed): serialization of association events** — evidence for concurrent attach and detach, conflicting association identities, reuse of detached association identities, rollback of concurrent mutations, and legitimate historical associations without a captured attach (TB-ADR29-12). **Not:** authoritative operational capture, complete coverage for ordinary development records, mandatory writer integration, resource authorization, personal SoD. |
| Package 2 | Operational actor guards; complete writer integration and mandatory capture (including first-binding and attach facts); resource authorization; authorized assignment lifecycle transitions; coordinated activation; complete initialization only for records created under active protection; proof that all pre-activation records stay historically incomplete; protected journal read interfaces where required. |
| Package 4 | Personal participation classification; historical cut-off evaluation; frozen actor sets and assurance; immutable determinations; independent publication decision logic. |

Tests: `apps/api/tests/test_participation_journal_postgres.py` (F01–F25),
`apps/api/tests/test_participation_journal_integrity_postgres.py` (correction pass, including
decision A cases) and `apps/api/tests/test_implementation_unbound_creation_postgres.py`
(decision B and the decision A/B migration behavior).

