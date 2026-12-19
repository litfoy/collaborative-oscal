# Participation journal foundation (ADR 0029 §7, §8, §9, §11, §13; milestone 29.1c4a)

Status: **schema and coverage foundation only. Not activated.** Migration `f3b8c2d6a9e4`
creates the System-scoped journal heads, the participation-event schema and the implementation
provenance marker. **No production code path captures participation events in 29.1c4a**, no
coverage becomes `complete`, and no event position is allocated. Capture, actor context
during capture, allocation, transition to `complete` and every consumer belong to 29.1c4b and
later, behind PO decisions. No claim is made that ADR 0029 personal SoD, participation
evaluation or capture is implemented.

## Objects

| Object | Purpose |
|---|---|
| `system_journal_heads(tenant_id, system_id, last_position, coverage_origin)` | One head per System, PK `(tenant_id, system_id)`, FK `(tenant_id, system_id) → information_systems(tenant_id, id)` (RESTRICT). `coverage_origin ∈ {legacy_gap, complete}`; `last_position >= 0`. |
| `participation_events` | Append-only event schema (see "Event shape"). No rows exist in 29.1c4a. |
| `control_implementations.provenance_complete boolean NOT NULL DEFAULT false` | Implementation-level coverage marker (ADR 0029 §7: legacy or bound-at-pre-capture implementations stay incomplete forever). |
| `uq_user_identities_id_actor_kind`, `uq_implementation_responsibilities_event_identity` | Unique keys that only serve as FK targets for event actor kind and assignment identity. |

### Pre-activation invariants (enforced for every role, including the owner)

- Every System has exactly one head, created in the **same transaction** by the owner-rights
  trigger `trg_system_journal_head_initialize` (`AFTER INSERT ON information_systems`). A
  rollback of the creating transaction or savepoint removes both; a failing initialization
  aborts the System insert. No System token is changed.
- A deferred constraint trigger `trg_system_journal_head_required` rejects at commit any
  System without head (also via `SET CONSTRAINTS … IMMEDIATE`). A head can only be removed
  together with its System in the same transaction, and only while it is an empty
  `legacy_gap` head at position 0 with no events (FK RESTRICT).
- Heads: identity and `coverage_origin` are immutable; `last_position` cannot change and
  `coverage_origin='complete'` cannot be created (`trg_system_journal_head_pre_activation`);
  no TRUNCATE.
- Events: append-only (`trg_participation_event_append_only`): no UPDATE, DELETE or
  TRUNCATE; `occurred_at` is replaced by `clock_timestamp()` on insert.
- `provenance_complete` cannot be inserted or updated to `true`
  (`trg_implementation_provenance`); the runtime has **no** INSERT/UPDATE privilege on the
  column (column-level INSERT grant on `control_implementations`).

These pre-activation guards are intentionally strict. Activation (29.1c4b+) must replace them
atomically with the authorized allocation and transition paths; they are not a business rule.

## Event shape

Database-enforced, independent of any future writer:

- **Routing:** `system_id`/`system_position` are both set (System-scoped event with position
  `>= 1`) or both NULL. Unrouted events are allowed only for implementation-scoped subjects
  (`control_implementation`, `implementation_responsibility`) of an implementation that is
  unbound **at write time**. The owner-rights trigger `trg_participation_event_routing`
  compares the event with the implementation's current binding; bound implementations must
  route to exactly their System. Heads are reached via FK `(tenant_id, system_id)`; positions
  are unique per System (`uq_participation_events_system_position`).
- **Subject/category matrix (`ck_participation_events_subject_category`):** `content`
  (insert/update/delete on any subject), `first_binding` (update of `control_implementation`),
  `responsibility` (insert/update of `implementation_responsibility`), `association`
  (insert/delete of `system_security_plan_implementation`).
- **Changed columns:** required for `content` events, NULL otherwise; for `content` updates
  non-empty, no NULL elements, lower-case column names and not bookkeeping-only
  (`updated_at`, `updated_by`, `concurrency_version`).
- **Operation label:** closed format `^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$`; no free text.
- **Actor:** `(actor_id, actor_kind)` references `user_identities(id, actor_kind)`.
- **Tenant/aggregate scoping:** every reference is composite with `tenant_id` (heads,
  implementation, SSP within the event System, assignment with its implementation, kind and
  role). The routing trigger additionally verifies the assignee of the referenced
  assignment.
- **First binding:** exactly one per implementation
  (`uq_participation_events_first_binding`); `binding_coverage` is `complete` only if the
  implementation provenance is complete at write time, otherwise `gap`.
- **Responsibility transitions:** `created` (named: `pending`; role-only: no state),
  `confirmed` / `declined` (`pending` → state), `removed` (state unchanged). Whether a
  transition is authorized is **not** decided by the schema; that is 29.1c4b+ capture work.
- **Association:** one attach (`insert`) and one detach (`delete`) per association identity
  (`uq_participation_events_association`).

## Migration `f3b8c2d6a9e4`

The upgrade locks the affected tables (`SHARE ROW EXCLUSIVE`), runs a read-only preflight and
aborts with deterministic findings (sorted, IDs listed, no repair) if:

- schema drift: missing or disabled prerequisite triggers of 29.1c2/29.1c3, missing
  prerequisite keys, pre-existing journal objects, columns or functions;
- business data: an assignment with a `confirmed`/`declined` decision (impossible before
  activation under TB-ADR29-11).

Classification is **derived**, not inferred: every existing System gets a `legacy_gap` head at
position 0; every existing implementation (bound or unbound) keeps `provenance_complete =
false`. No event is backfilled, no history reconstructed, no business row updated (verified by
`xmin` and full-row fingerprints).

Downgrade refuses (and changes nothing) if any journal evidence exists: events, an allocated
position, a `complete` head or complete provenance. Otherwise it reproduces the exact 29.1c3
catalog (verified against a fresh `a7c3e9f1b5d2` installation).

## Privileges

`system_journal_heads` and `participation_events` are owned by `oscal_owner`; `PUBLIC`,
`oscal_runtime` and `oscal_provisioner` have no privilege (not even SELECT, so no metadata or
existence leak through business roles). Functions run with a fixed `search_path`, schema-
qualified references, no dynamic SQL and explicit EXECUTE revocation;
`initialize_system_journal_head` and `protect_participation_event` are `SECURITY DEFINER`
because they must read or write objects the invoker cannot access.

## Explicitly out of scope (29.1c4a)

Capture of any event; actor context in capture; position allocation; transition to
`complete` heads or provenance; journal reads, APIs or UI; participation evaluation; personal
SoD; resource grants; activation. See TB-ADR29-12.

Tests: `apps/api/tests/test_participation_journal_postgres.py` (F01–F25).

