# ADR 0004: Store relational ownership and OSCAL revision snapshots

- **Status:** Accepted
- **Date:** 2026-11-09

## Context

Catalog content is versioned OSCAL data with nested structures that evolve by OSCAL
revision. Tenant ownership, catalog identity, revision lifecycle, and common query
paths still need relational integrity. Flattening the full OSCAL catalog into
application tables would lose extensibility and couple domain entities to a
serialization model.

## Decision

Use PostgreSQL relational tables for tenants, organizations, logical catalogs,
revision metadata, and tenant/revision-scoped group and control query indexes. Store
the complete OSCAL JSON document as authoritative JSONB on each catalog revision.
Treat the indexes as rebuildable projections, not the source of OSCAL content.
Compute a deterministic SHA-256 digest over compact UTF-8 JSON with sorted object
keys, preserved Unicode, and non-finite values disallowed.

Give each logical catalog an application-generated UUID independent of any OSCAL
document. Give each stored catalog revision a separate UUID and unique sequential
revision number within its tenant/catalog. Preserve the document UUID and metadata
from OSCAL content; do not generate or replace them during storage or projection.
Draft revisions may transition to published only with a publication timestamp;
published revisions are immutable at the database boundary.

## Consequences

Unknown OSCAL fields and nested content remain preserved in JSONB while relational
queries use indexed fields and paths. Control identifiers are unique only within a
specific revision, so they can repeat across catalogs and revisions. Import and
editing must use the OSCAL adapter boundary and must not treat projections as
authoritative. Full NIST Metaschema semantic validation remains future work.

The digest is deterministic for the JSON values handled here, but it does not claim
RFC 8785 number canonicalization. Imported Catalog and historical documents remain
authoritative and are not rewritten through Trestle models. For compatible
application-authored OSCAL documents, use the corresponding generated Trestle
model and independently validate the serialized document against the versioned
official NIST schema. See [ADR 0012](0012-oscal-versioned-schemas.md) and the
[Catalog import guide](../catalog-import.md) for the validation boundary and
limitations.

## Proposed amendment — 2026-12-27 — Catalog revision authority

On 24 December 2026 the Product Owner approved Git-authoritative OSCAL
document storage with incremental migration strategy B. This amendment
proposes the scope of partial supersession under
[ADR 0033](0033-git-authoritative-oscal-document-storage.md).

### Scope and effective point

Only the requirement to store the complete catalog document as authoritative
JSONB changes. The accepted decision continues to govern every existing catalog
revision until an explicitly authorized cutover covers that revision.
Acceptance of the target design or introduction of the repository services in
[ADR 0034](0034-git-repository-architecture.md) does not perform a cutover.

| Revision state | Authoritative catalog content |
|---|---|
| Existing revision before cutover, including comparison runs | PostgreSQL JSONB |
| Complete application-managed revision covered by cutover | Exact document revision in Governance Git |
| External original discovered through a Technical Repository | The external publisher remains authoritative |

Each revision has one authoritative content source. After cutover, any retained
JSONB copy of a migrated document is secondary. Registration, synchronization
and indexing alone never turn an external original into a Governance document.

### Continuing relational guarantees

PostgreSQL retains tenant ownership, logical catalog and revision IDs, revision
numbers, lifecycle state, publication timestamps and the binding to the exact
content. Preserve OSCAL UUIDs and metadata independently of application IDs.
Keep group and control indexes rebuildable and scoped to their catalog revision.

Preserve database enforcement of published revision immutability, including
protection against rebinding a published revision. A Git-backed binding must
identify the repository, immutable commit, path and any required fragments.
A branch tip cannot replace an unavailable or unverifiable revision. Report
the failure instead of serving current content under a historical identity.

### Content preservation and migration

Retain the deterministic JSON digest defined above. Track original-byte
digests separately where original bytes exist. Preserve unknown fields and
nested content. Follow [ADR 0002](0002-oscal-adapter-boundary.md) and
[ADR 0012](0012-oscal-versioned-schemas.md) for parsing and validation.

When only JSONB survives, identify the resulting document as a reconstruction.
Do not claim original formatting or populate missing historical digests with
values computed from reconstructed bytes. Verify content, bindings, access
and historical reads before cutover. Cross-store recovery and rollback must
cover revisions created after cutover. This amendment authorizes no migration,
deletion of existing data or change to publication permissions.
