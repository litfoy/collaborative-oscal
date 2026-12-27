# Technical Git repositories: first backend increment

The repository API is separate from native Catalog import and publication. A Technical
Repository is an upstream source registration, not a business Catalog, and synchronization
does not create Catalog revisions, grant assessment access, change mappings, or change document
authority. The same Catalog bytes in two sources remain two occurrences. No upstream data is
written. There is no generic Git, history, clone, or transfer API.

## Configuration and capability boundary

- Apply Alembic revision `43a572d6340e` (or `upgrade head`) as the database owner. In separate-role
  installations rerun `python -m app.persistence.database_roles apply-privileges` with the owner
  credential. The migration adds only the three `technical_repository_*` tables. Downgrade
  refuses to discard registrations and retained bytes; the empty-schema downgrade is reversible.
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
- Governance bootstrap and the local acquisition tests require a server-installed `git`
  executable. Registration and offline reads do not. This increment does not change the API
  container image.
- `GOVERNANCE_REPOSITORY_ROOT` is optional. To initialize a tenant workspace, trusted internal code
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
| `POST /{source_id}/sync` | Explicitly refresh the registered branch ref. Returns `204` on installation or reuse, `422` on a rejected candidate, `409` on stale/inactive state, or `503` when acquisition is disabled or busy. |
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

Validated original bytes and the visible binding are committed in one bounded PostgreSQL command
after Git staging has been discarded. Earlier readers keep a consistent snapshot of the previous
view. A rejected candidate never replaces any visible file; a stale attempt cannot overwrite a
newer result or its status. Failed attempt information is separate from the current pin. Missing
or corrupt retained inputs are an error, not permission to read a moving branch tip.

Only activated snapshots are retained, not upstream Git history or unrelated files. They are
append-only for the runtime role; the quota counts original bytes plus a bounded per-row accounting
charge, not PostgreSQL disk/WAL consumption. No automatic eviction, protected evidence retention,
or general recovery protocol is introduced. Once the configured quota is exhausted, new pins are
refused rather than deleting existing data. Temporary Git staging is removed on normal completion
and handled failures; forced process termination can leave private temporary directories behind.

**Deferred Option B:** Revisit Trestle-native split-model assembly behind the OSCAL adapter.
Before enabling it, verify complete fragment discovery, rejection of missing fragments, confinement
to the pinned workspace, source provenance, and comparison across representations. This is separate
from the approved incremental storage migration strategy B.

## Verification commands

From `apps/api` with the existing disposable PostgreSQL `_test` and separate-role test settings:

```sh
.venv/bin/pytest -q --tb=short --require-database-roles \
  tests/test_git_repository_adapter.py tests/test_technical_repository_api.py \
  tests/test_catalog_import.py tests/test_catalog_import_routes.py \
  tests/test_catalog_api.py tests/test_demo_authentication.py
.venv/bin/pytest -q --tb=short --require-database-roles
```

From the repository root, using the existing API virtual environment and a local mypy installation:

```zsh
apps/api/.venv/bin/ruff check apps/api \
  packages/oscal/src/collaborative_oscal_oscal/repository_catalogs.py \
  migrations/versions/43a572d6340e_technical_git_repositories.py
MYPYPATH="$PWD/apps/api:$PWD/packages/oscal/src" mypy \
  --python-executable "$PWD/apps/api/.venv/bin/python" --follow-imports=silent \
  --ignore-missing-imports apps/api/app/api/technical_repository_routes.py \
  apps/api/app/application/{git_adapter,git_repositories,repository_contracts,repository_policy,repository_validator,technical_repository_service}.py \
  apps/api/app/persistence/{base,repository_models,technical_repositories}.py \
  packages/oscal/src/collaborative_oscal_oscal/repository_catalogs.py
```



