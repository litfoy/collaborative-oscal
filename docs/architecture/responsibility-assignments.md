# Stable responsibility assignments (ADR 0029 6 D1, 7, 9.8, 13.3; milestone 29.1c3)

## Scope

`implementation_responsibilities` holds operational responsibility assignments of the
Implementation Register (accountable / responsible / participant, a role text and an optional
named tenant member). They are application state, not OSCAL `responsible-parties` or
`responsible-roles`, and are never serialized into OSCAL documents. Milestone 29.1c3 changes no
OSCAL document, property, UUID or digest.

## Assignment identity and diff

- Each assignment ID permanently fixes tenant, implementation, kind, role and optional assignee.
- `ImplementationService.update` diffs the requested set against the active assignments
  (`diff_responsibilities` in `app/domain/implementations.py`): unchanged assignments are
  retained without any write, missing ones are removed, new ones inserted with a fresh ID.
  Order alone is never a change. Any attribute change is a removal plus a new assignment.
- Duplicate logical assignments in a request (including role-only duplicates) are rejected
  (`InvalidImplementation`), never silently deduplicated.
- One effective command advances the implementation concurrency token exactly once, however
  many assignments change; a no-op does not advance it.
- New named assignments require active tenant membership; retained unchanged assignees are not
  revalidated.

## Lifecycle and decision state

- `removed_at`: NULL = active; set once to the removing transaction time (`now()`), then
  terminal. Removed rows are retained history and confer no responsibility (read paths and the
  SSP `responsibilities_omitted` diagnostic filter `removed_at IS NULL`).
- `decision_state`: `pending | confirmed | declined` for named assignments, NULL for role-only
  assignments (CHECKs `ck_responsibilities_decision_state`, `ck_responsibilities_decision_shape`).
- **Pre-activation rule (PO decision, 29.1c3).** Until the ADR 0029 Package 2 activation every
  named assignment is `pending`, including self-assignments. The database supplies `pending`;
  `confirmed`/`declined` are rejected on INSERT and UPDATE for every role. Package 2 replaces the
  trigger function atomically with actor-aware enforcement together with compatible writers.

### Package 2 activation obligations (mandatory, TB-ADR29-11)

- Replace the pre-activation trigger rule atomically with actor-aware assignment lifecycle
  enforcement, in the same change as the authorized confirm/decline commands and participation
  capture.
- Preserve every existing `pending` assignment unchanged. Never infer, backfill or migrate a
  historical confirmation or decline.
- An assignment created before activation stays eligible for a legitimate, explicit
  confirmation or decline by its authorized assignee after activation. Decision semantics
  (ADR 0029 6 D1):
  - **Confirmation** is permanent implementation participation by the assignee **from the
    actual confirmation event onwards**.
  - **Decline** is a journaled decision but is **not** implementation participation by the
    declining assignee. It clears the blocking effect of the active pending assignment.
  - Neither decision establishes retroactive participation or repairs a historical coverage
    gap (for example for documents published while the assignment was `pending`).
- Removed assignments (tombstones) remain terminal and cannot be confirmed or declined.
  Removal ends the assignment but never erases participation that was previously recorded by
  a confirmation.

## OSCAL interoperability and governance boundaries

- **Application state, not OSCAL.** Assignments are operational Implementation Register state.
  They are not OSCAL `responsible-parties`/`responsible-roles` and are never serialized into
  OSCAL. Assignment IDs, `removed_at` tombstones and `decision_state` never appear in OSCAL
  output; there is no OSCAL property, extension or UUID for them.
- **Diagnostic only.** SSP draft validation and publication count **active** assignments of
  included implementations in the `responsibilities_omitted` warning (no OSCAL role/party
  identity mapping exists). Tombstones neither trigger nor inflate that count.
- **Read paths.** `ImplementationService` (`get`, `list`, `update` results) and the SSP
  diagnostic are the only readers of `implementation_responsibilities`; both filter
  `removed_at IS NULL`. Removed assignments confer no current responsibility (participation
  recorded by an earlier confirmation is unaffected; see above).
- **Historical documents.** Published SSP/AP/AR versions, their stored documents and canonical
  hashes are untouched by assignment changes and by migration `a7c3e9f1b5d2`; a later SSP
  version reflects only active state and still omits assignments.
- **Governance boundary.** `decision_state` and tombstones are governance evidence for ADR 0029
  inside the application (participation capture in Package 2; personal SoD evaluation in
  Package 4). Any future OSCAL representation of responsibilities requires an explicit
  role/party identity mapping decision; it is not part of 29.1c3, of the Package 2 activation
  or of Package 4.

## Database enforcement (every role)

Trigger `trg_implementation_responsibility_lifecycle` (row) and
`trg_implementation_responsibility_no_truncate` (statement), function
`protect_implementation_responsibility` (owner-owned, `SECURITY INVOKER`,
`search_path = pg_catalog, pg_temp`, no EXECUTE grant):

| Rule | Error (SQLSTATE / constraint name) |
| --- | --- |
| Identity columns immutable | 23514 / `trg_implementation_responsibility_identity` |
| No decision other than `pending` before Package 2; decisions final | 23514 / `trg_implementation_responsibility_decision` |
| No row born removed; removal only to `now()`; removed rows terminal | 23514 / `trg_implementation_responsibility_lifecycle` |
| No DELETE, no TRUNCATE | 23001 / `trg_implementation_responsibility_retained` |

Further constraints: partial unique index `uq_implementation_responsibilities_active`
(tenant, implementation, kind, user, role) `NULLS NOT DISTINCT WHERE removed_at IS NULL`
replaces `uq_implementation_responsibility` (duplicate role-only rows were possible); tombstones
do not block a fresh assignment with the same attributes. `fk_responsibilities_implementation`
changes from `ON DELETE CASCADE` to `ON DELETE RESTRICT`.

Runtime privileges (`RUNTIME_TABLE_ACCESS`): SELECT; INSERT(id, tenant_id, implementation_id,
kind, user_id, role); UPDATE(removed_at). No DELETE. `decision_state` and all identity columns
are protected.

## Migration `a7c3e9f1b5d2` and preflight

Run as the owner under the maintenance fence (ADR 0029 §13.1), after a verified backup, from
head `d9e2a6b4c1f8`. The migration locks `implementation_responsibilities`,
`control_implementations` and `tenant_memberships` (`SHARE ROW EXCLUSIVE`) and runs a
deterministic preflight: schema findings (missing prerequisites, objects already present) and
data findings (`duplicate_logical_assignment` including role-only duplicates,
`assignment_implementation_tenant`, `assignment_membership_tenant`, `assignment_kind`). Each
finding names code, table, count and up to 20 assignment IDs, never role text or user data. Any
finding aborts inside the Alembic transaction; nothing is repaired, merged or deleted.

Existing named assignments become `pending` (unconfirmed, §13.3); role-only assignments get no
decision; all rows remain active. No confirmation, decline, actor, time or historical removal is
inferred.

Downgrade is a pre-release rehearsal tool only. It refuses while any assignment is removed or
carries a decision other than `pending`; otherwise it restores the exact 29.1c2 schema
(asserted against a fresh `d9e2a6b4c1f8` installation).

## Evidence

- `tests/test_responsibility_assignments.py`: diff and uniqueness rules (no database).
- `tests/test_responsibility_assignments_postgres.py`: runtime-credential service behaviour
  (stable IDs, tombstones, re-add, single token advance, duplicate and stale rejection),
  runtime privilege denials (42501), owner-level trigger/FK/unique-index invariants in
  rolled-back transactions, pre-activation decision rejection for owner and runtime
  (self, other and role-only assignments), membership lifecycle (unchanged inactive assignee,
  new inactive assignee rejected, removal, reassignment), OSCAL boundaries (reads, the
  `responsibilities_omitted` count, historical document hashes, no assignment data in a new
  SSP version), migration rehearsal on populated 29.1c2 state, fail-closed preflight,
  downgrade refusal and exact-schema downgrade.
- Concurrency evidence uses real concurrent PostgreSQL sessions (a second session observed
  blocked through `pg_blocking_pids`): conflicting service updates from the same token
  (one token advance, no lost/duplicate assignment, no accidental tombstone, loser stale
  without effect) and raw runtime writers without the cooperative gate (duplicate active
  insert rejected by the partial unique index; double tombstone rejected by the trigger).
  `test_stale_update_changes_no_assignment` is sequential stale-token evidence only.
- Rollback: a database failure on the INSERT after the tombstone UPDATE was executed rolls
  back the tombstone, the token advance and the implementation fields together.

## Deferred

Sequencing follows ADR 0029:

- **Package 2:** actor-aware assignment lifecycle enforcement (including the ADR 0029 6 D1
  start states, e.g. a human self-assignment starting confirmed), authorized confirm/decline
  commands and participation capture (TB-ADR29-11).
- **Package 4:** personal SoD classification, evaluation and immutable determinations.

UI changes for assignment history are not part of 29.1c3.
