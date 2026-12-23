# Command transactions and the installation write gate (ADR 0029 §10, D6/D7/D8, milestones 29.1b, 29.1c1)

Status: implemented for development and tests; **not activated** as an installation
architecture (Compose still uses the transitional single credential). The actor-context
foundation (29.1c1) exists but is not yet wired into production commands. The
participation journal schema and coverage foundation (29.1c4a) are implemented but
not yet accepted. Operational participation capture is inactive; resource-specific
grants and personal SoD are not implemented. ADR 0022 optimistic
concurrency semantics are unchanged.

Source of truth: `apps/api/app/persistence/command_boundary.py` (gate, boundary, retry),
`apps/api/app/api/commands.py` (REST adapter).

## Installation gate

Every supported writer takes `SELECT pg_advisory_xact_lock(8188815197680786)` on its business
connection as a separate statement (autoflush suppressed) before any decision-relevant read,
row lock, DML or flush. It is held until the outer transaction commits or rolls back; a
savepoint rollback never releases it. The gate is cooperative: arbitrary SQL does not honour
it, and it does not replace constraints, ACLs, triggers or ADR 0022 token checks. There is no
second advisory key (the Compose seed key `5506136920904621` was removed).

## Command transaction contract

A command (`CommandBoundary.transaction()`):

1. opens a **fresh** Session (rejects one with an open transaction, pending changes or loaded
   state) and an explicit **READ COMMITTED** transaction;
2. sets transaction-local bounds in one statement that touches no table:
   `lock_timeout` = gate bound, `statement_timeout`, and on PostgreSQL ≥ 17
   `transaction_timeout`;
3. takes the gate, then narrows `lock_timeout` to the row-lock bound;
4. re-evaluates the caller's authorization inside the gated transaction (REST: active
   membership and tenant permission; denied → 403);
5. runs the business operation with the caller's **original** expected concurrency tokens;
6. flushes, commits and closes (or rolls back and closes). The boundary is the single
   transaction owner.

Nested application services never commit, open connections or take the gate again; they
inherit the outer transaction. `gated_session` / `ensure_installation_gate` accept exactly:

| Context | Behaviour |
|---|---|
| Session gated by a `CommandBoundary` | inherit (no-op) |
| Session bound to a caller Connection whose current transaction holds the gate (seed savepoint scopes) | inherit (no-op) |
| Fresh Engine-bound Session whose transaction has not acquired a connection (direct/standalone service call) | run as a command on that transaction: READ COMMITTED, interactive bounds, gate first, flush inside the scope, error translation; the session scope owns commit/rollback; no retry |
| Anything else (transaction already executed SQL, pending changes, caller Connection without the gate) | rejected with `UnsupportedTransactionContext`; never repaired |

The gate mark is keyed to the current root transaction object, so a pooled connection reused
by a later transaction never inherits it.

## Bounds and retries

| Setting (environment variable) | Interactive default | Batch (CLI, seeds) default |
|---|---|---|
| `COMMAND_GATE_TIMEOUT_MS` / `BATCH_COMMAND_GATE_TIMEOUT_MS` | 10 s | 120 s |
| `COMMAND_LOCK_TIMEOUT_MS` (row locks after the gate) | 5 s | 5 s |
| `COMMAND_STATEMENT_TIMEOUT_MS` / `BATCH_COMMAND_STATEMENT_TIMEOUT_MS` | 30 s | 300 s |
| `COMMAND_TRANSACTION_TIMEOUT_MS` / `BATCH_COMMAND_TRANSACTION_TIMEOUT_MS` | 120 s | 1800 s |
| `COMMAND_MAX_ATTEMPTS` | 3 | 3 |

`run_command` re-runs a **whole** command — fresh Session, gate, authorization and business
checks, original inputs and tokens — only after a confirmed rollback (`40P01` deadlock,
`40001` serialization failure), with bounded backoff. It never retries stale tokens,
authorization denials, validation failures, gate timeouts, statement/lock/transaction
timeouts or an uncertain commit. A failure during COMMIT other than a server-reported
integrity violation is reported as `CommandOutcomeUnknown` (REST 500 "reload before
retrying"); gate timeouts, timeouts and exhausted retries map to 503 with `Retry-After`.

Entry points using the contract: all REST mutations (`run_api_command` +
`tenant_command_boundary`), REST catalog import, CLI `bootstrap-demo`, `bootstrap-admin`,
`create-tenant`, `import-catalog` and `seed-ai-governance-demo[-local]`, and the Compose
catalog seed (`infrastructure/docker/seed-demo-catalog.py`). CLI `import-catalog` and the
Compose seed read their input file before the gated transaction; the AI governance seed still
reads its local files inside it (TB-ADR29-07).

### Retry ownership (ADR 0029 §10 D8.4)

Whole-command retry belongs to the command entry point, never to a nested operation:

| Writer | Transaction owner | Retry |
|---|---|---|
| REST mutation (`run_api_command` + `tenant_command_boundary`) | `CommandBoundary` | whole command, bounded |
| CLI commands, AI governance seed, Compose seed (`run_command` + `CommandBoundary`) | `CommandBoundary` | whole command, bounded |
| Nested service / unit of work inside one of the above | the outer boundary | none; errors propagate to the owner |
| Standalone direct service write (fresh Engine-bound transaction) | the caller's session scope | **single attempt**; known rollbacks are reported as `RetryableCommandRollback`, timeouts and uncertain commits are translated; a caller that needs retries wraps the *whole* call in `run_command` |
| Raw `SQLAlchemyUnitOfWork(session_factory)` on a fresh Engine-bound transaction | the unit of work | same as the standalone service write |

Production inventory (29.1b): every production write enters through a row of the first two
kinds. Standalone service writes and raw-factory units of work on a fresh transaction are used
only by tests and trusted scripts; raw-factory units of work in production code
(`ai_governance_demo.py`, `seed-demo-catalog.py`) are always joined to the seed's gated
command and therefore nested. Identity resolution during authentication is a deliberately
ungated write (ADR 0029 §10); tenant listing and authorization reads are not writes.

`transaction_timeout` (PostgreSQL ≥ 17) terminates the backend (`25P04`); the command fails as
`CommandTimeout` after one attempt, nothing persists, and the pool replaces the terminated
connection (`test_command_contract_hardening.py`).

## Actor context (ADR 0029 D6, milestone 29.1c1)

Source of truth: `apps/api/app/persistence/actor_context.py`.

- `ActorContext(actor_id, tenant_id, operation)` is a typed, immutable value: non-nil UUIDs and
  an operation label matching `[a-z][a-z0-9_]*([.:][a-z][a-z0-9_]*)*` (max. 128 characters).
- `CommandBoundary(..., actor_context=...)` is the single extension point. When given, the
  context is set **after the gate and before authorization, autoflush, savepoints or business
  SQL** with one parameterized statement:
  `set_config('collaborative_oscal.actor_id'|'.tenant_id'|'.operation', :value, true)`.
  Values are bound, never interpolated. Without a context the boundary behaves as in 29.1b
  (optional foundation path); there is no fallback or default actor.
- Establishment is rejected outside a gated transaction (`UnsupportedTransactionContext`),
  twice in one transaction, or when foreign/partial settings already exist.
  `require_actor_context` verifies the **actual PostgreSQL settings** against the established
  context; missing (`NULL` or `''`), partial, malformed or diverging values raise.
- Joined boundaries (seed savepoint scopes) inherit; a different actor or tenant is rejected
  as substitution; a missing outer context is rejected.
- `nested_operation(session, label)` flushes under the outer label, opens a savepoint, sets the
  nested label inside it and restores the outer label after release; on savepoint rollback
  PostgreSQL restores the outer value and the helper verifies it. The gate, connection and
  outer transaction are unchanged.
- Settings are transaction-local: commit, rollback, failure, timeout or invalidation discard
  them; pooled connections never carry them into a later transaction (tested with a
  one-connection pool). `run_command` retries open a new transaction, so the context is set
  afresh on each attempt.

Trust boundary: the context is an assertion by a trusted application writer. It is **not**
proof of a token, a natural person, assurance, authorization, independence or coverage. Any
code running as `oscal_runtime` can set these settings; enforcement that depends on them
(29.1c2+) must combine them with the gate, privileges and database-side checks. No trigger
reads the context in 29.1c1.

## Reads

Pure reads use `read_scope` / `snapshot_read_transaction`: REPEATABLE READ, READ ONLY, no gate,
no row locks (PostgreSQL rejects `FOR UPDATE`/`FOR SHARE` there with `25006`). SSP validation
and the Compliance Explorer are lock-free reads.

## Row locks and privileges

Row locks remain only on aggregate rows the runtime role may update (ADR 0022 mutation
entry points). Catalogs, catalog revisions and SSP associations are no longer row-locked by
the application; the revision-lock triggers run as owner (`SECURITY DEFINER`, see
[database-roles.md](database-roles.md)).

## Remaining limitations

- Not activated: Compose, administrative CLI commands and the Compose seed still use the
  owner/superuser credential (Package 2). The Compose seed still creates `compose_demo_seeds`.
- The gate serializes all application writes installation-wide (TB-ADR29-01).
- Most of the existing integration suite still runs on the owner credential (TB-ADR29-06).
- Writers that do not use the application (arbitrary SQL) are not serialized by the gate;
  constraints, ACLs and triggers remain the integrity boundary.
- Actor context is not wired into REST/CLI/seed commands and nothing consumes it yet
  (29.1c2+/Package 2).
- Residual 29.1b observation 1 (TB-ADR29-08) is resolved: database errors while a standalone
  `gated_session`/`SQLAlchemyUnitOfWork` sets its bounds or acquires the gate now receive
  the same command translation as later errors (known rollback → `RetryableCommandRollback`,
  timeout → `CommandTimeout`); `InstallationGateTimeout` and non-eligible errors are
  unchanged, and there is still no retry inside a standalone command.
- Residual 29.1b observation 2 (TB-ADR29-09): batch commands are bounded by time and attempts
  only; the mandatory D8.4 batch-size bound for seed/CLI batches is assigned to Package 2.

