# Technical Git repositories: local storage correction in progress

**Verification gate:** This local implementation has not yet passed the separate-role
PostgreSQL integration suite. Do not deploy the new migration or rely on the storage
transition until the upgrade, grant, rollback and recovery scenarios have been verified
against a disposable populated database.

The repository API is separate from native Catalog import and publication. A Technical
Repository is an upstream source registration, not a business Catalog, and synchronization
does not create Catalog revisions, grant assessment access, change mappings, or change document
authority. The same Catalog bytes in two sources remain two occurrences. No upstream data is
written. There is no generic Git, history, clone, or transfer API.

## Configuration and capability boundary

- Apply Alembic through revision `7d01a06bc931` (or `upgrade head`) as the database owner. In separate-role
  installations rerun `python -m app.persistence.database_roles apply-privileges` with the owner
  credential. The initial `43a572d6340e` revision adds only the three
  `technical_repository_*` tables; its downgrade refuses to discard registrations and retained
  bytes. A downgrade of the empty schema is reversible.
- Revision `7d01a06bc931` adds snapshot `content_storage` and occurrence `storage_kind`,
  including an explicit authority for snapshots with no Catalogs, and permits NULL `content` **only** on
  Git-backed Catalog occurrences. Existing rows default to `legacy` and keep their exact
  bytes and original-download behavior. A downgrade refuses to discard Git-backed rows;
  no migration contacts upstreams, removes legacy originals or invents a Git commit.
- `REPOSITORY_POLICY` is operator-supplied JSON. It defaults to unset, with no approved sources.
  Supply a `version`, a `sources` array of `{tenant_id, locator, roots}` records, and a `limits`
  object with `seconds`, `concurrent`, `sources_per_tenant`, `objects`, `files`, `tree_depth`,
  `file_bytes`, `tree_bytes`, `transfer_bytes`, and `tenant_bytes`. The allowlist is exact by
  tenant and HTTPS repository; roots may be narrowed, never broadened beyond the allowlist. The
  explicitly approved root `.` means the whole tree. Change approvals by restarting API workers
  with the new policy. Read authorization depends on the allowlist, not transport availability.
- **Live acquisition is disabled even with a policy configured.** The API assembly wires no
  transport. Tests inject a read-only transport backed by explicitly controlled local Git objects;
  no API input becomes a filesystem source. Before live acquisition can be considered, approve
  production sources, roots, usage/retention/redistribution rights and quotas. Implement and verify
  anonymous HTTPS with certificate and connection-time public destination checks, DNS change and
  redirect rejection, and hard transfer, storage, object expansion, parser and cancellation bounds.
  Syntax and local object checks do not establish those guarantees. Current concurrency accounting
  is per service instance; the fixture transport and in-process parser are not production isolation.
- Governance bootstrap, local acquisition and offline reads of Git-backed pins require a
  server-installed `git` executable. Registration and legacy PostgreSQL reads do not. This increment does not change the API
  container image.
- Set `REPOSITORY_ROOT` to an existing, canonical, absolute directory privately owned by
  the API OS user (0700). Existing `GOVERNANCE_REPOSITORY_ROOT` is a fallback; specifying
  both with different values fails configuration validation. No automatic relocation occurs.
  Local workspaces are `<root>/<tenant-id>/governance/` and
  `<root>/<tenant-id>/technical/<source-id>/`. Each Technical source has its own Git
  object database, worktree, origin binding and sibling lock file. This path is never
  accepted from an HTTP request. Without a root, local Git-backed synchronization
  cannot run; legacy reads remain available.
- Governance initialization is optional. To initialize a tenant workspace, trusted internal code
  with a known tenant ID calls `create_governance_repository_service().initialize(tenant_id)`.
  The root must already exist, be absolute and canonical, and be private to the server's OS user.
  Bootstrap is idempotent and creates one empty Git workspace under `<root>/<tenant-id>/governance`
  with the Trestle 5.2.1 `.trestle` and model directories (including `catalogs` and
  `mapping-collections`). It creates no commits, remote configuration or transfers. There is no
  REST bootstrap endpoint and no automatic initialization from tenant registration or reads.

## Tenant API

Use a bearer access token with the indicated active tenant membership. The examples below show
relative requests under `/api/v1/tenants/{tenant_id}/technical-repositories`; the locator is an
illustrative test-only value. Only tenant administrators have both `repository:manage` and
`repository:sync`; these rights are checked independently. Reads require `catalog:read` and
current source approval. The demo editor receives neither write permission for repositories.

| Method and path | Example or behavior |
| --- | --- |
| `POST` (base URL) | Register with `{"name":"Team A","locator":"https://git.example.test/team-a/oscal.git","ref":"refs/heads/main","roots":["."]}`. Returns `201` and the source ID and version. No fetch. |
| `GET` (base URL), `GET /{source_id}` | List or inspect approved registrations. |
| `PUT /{source_id}` | Replace configuration with `{"expected_version":1,"name":"Team A","ref":"refs/heads/main","roots":["oscal"]}`. The locator is immutable; a different upstream needs its own registration. |
| `POST /{source_id}/deactivate?expected_version=2` | Stop future refreshes without deleting retained inputs. Still-approved local results remain readable. |
| `POST /{source_id}/sync` | Explicitly refresh the registered branch ref. Returns `204` on installation or reuse, `422` on a rejected candidate, `409` on stale/inactive state, or `503` when acquisition is disabled, busy, or post-commit worktree advance fails. |
| `GET /{source_id}/sync-status` | Show the visible generation, full commit, activation age and last recorded attempt, including safe validation diagnostics. |
| `GET /{source_id}/catalogs` | List occurrences in the current validated pin with paths, UUIDs, versions and original/parsed SHA-256 digests. |
| `GET /{source_id}/catalogs/original?commit={full_commit}&path=oscal%2Fcatalog.json` | Return the exact JSON bytes only if both commit and path identify a current visible Catalog. Serve as an attachment; no live fallback. |

Configuration and browsing never initiate repository acquisition. A narrowed scope hides a
previous pin that is not wholly within its new roots; it never serves a filtered mixture. A
revoked approval hides the registration from lists and denies inspection and diagnostics. A
revoked membership fails the tenant permission check even when material was previously read.

## Validation and retention limits

The local adapter inspects one pinned Git commit without checkout, filters, hooks, submodule
recursion, or LFS retrieval. It accepts safe regular paths under the approved roots, inspects
pinned tree metadata for known fragment layout clues, and feeds bounded bytes directly to the
OSCAL adapter. Catalog validation uses the existing ADR 0012 version dispatch and index integrity
checks. Original bytes are never reserialized; parsed digests are not byte-comparison digests.
Links, back-matter resource references and citations are inert; their targets are never fetched
or claimed to be resolved. A clearly recognized unrelated OSCAL root such as AR is not validated.

Only complete single-file JSON Catalogs are supported. Discovery checks `.json` and object-shaped
files (including extensionless files) and uses Trestle layout hints to flag suspected split shells
and fragments. A malformed `.json` that cannot be ruled out is ambiguous and blocks the whole
candidate, even if it was intended as unrelated. A metadata-only Trestle Catalog in a Catalog
model directory is also ambiguous. Unconventional non-JSON files and wholly missing fragments
with no structural clues cannot be identified reliably. No distributed model is assembled.

With the injected local test transport, synchronization fetches into the same clone,
validates a pinned commit before installation, protects it with `refs/oscal/pins/<commit>`
and commits a metadata-only PostgreSQL binding. A process-local semaphore limits concurrent
acquisitions and a per-source OS file lock serializes mutation across workers. The worktree
is advanced after commit by materializing checked regular Git blobs, not by Git checkout
(no publisher hooks or filters). No application code authors, commits, pushes or merges team
content. The completion marker is removed before worktree mutation. If advance fails after
database commit, the API returns `503 REPOSITORY_WORKTREE_UNAVAILABLE`; the database pin and
successful observation remain visible. On the next authorized sync, a missing worktree
completion marker triggers offline repair from the DB-bound protected
pin before fetching. Original downloads resolve the database-bound commit directly from Git
and never trust workspace bytes. An already stale worktree is not offered as an API read.
Repair on offline read without a sync, and independently tested process-interruption recovery
remain outstanding. A rejected candidate cannot replace the bound database view;
Git may contain orphaned fetched objects until explicitly reviewed cleanup.

Local fetches can retain unrelated objects and Git history. Approve acquisition and
retention rights for that entire scope before enabling a transport. Configured object,
expanded, transfer, and local storage budgets must cover retained objects and workspace
materialization; exceeding them refuses activation. Protected pins prevent routine Git
pruning of activated commits. No automatic garbage collection or evidence retention
guarantee is provided by the clone. Legacy PostgreSQL originals remain protected and
readable separately; Git-backed rows store no duplicate document body.

**Deferred Option B:** Revisit Trestle-native split-model assembly behind the OSCAL adapter.
Before enabling it, verify complete fragment discovery, rejection of missing fragments, confinement
to the pinned workspace, source provenance, and comparison across representations. This is separate
from the approved incremental storage migration strategy B.

## Verification commands

From `apps/api` with the existing disposable PostgreSQL `_test` and separate-role test settings:

```sh
.venv/bin/pytest -q --tb=short --require-database-roles \
  tests/test_git_repository_adapter.py tests/test_repository_schemas.py \
  tests/test_technical_repository_api.py \
  tests/test_catalog_import.py tests/test_catalog_import_routes.py \
  tests/test_catalog_api.py tests/test_demo_authentication.py
.venv/bin/pytest -q --tb=short --require-database-roles
```

From the repository root, using the existing API virtual environment and a local mypy installation:

```zsh
apps/api/.venv/bin/ruff check apps/api \
  packages/oscal/src/collaborative_oscal_oscal/repository_catalogs.py \
  migrations/versions/43a572d6340e_technical_git_repositories.py \
  migrations/versions/7d01a06bc931_technical_git_backing.py
MYPYPATH="$PWD/apps/api:$PWD/packages/oscal/src" mypy \
  --python-executable "$PWD/apps/api/.venv/bin/python" --follow-imports=silent \
  --ignore-missing-imports apps/api/app/api/{technical_repository_routes,repository_schemas}.py \
  apps/api/app/application/{git_repositories,validation}/*.py \
  apps/api/app/application/repository_contracts.py \
  apps/api/app/infrastructure/git/*.py \
  apps/api/app/domain/git_repositories/*.py \
  apps/api/app/persistence/git_repositories/*.py \
  packages/oscal/src/collaborative_oscal_oscal/repository_catalogs.py
```



