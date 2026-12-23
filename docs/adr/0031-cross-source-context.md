# ADR 0031: Cross-source relationships and historical assessment context

- **Status:** Proposed
- **Date:** 2026-12-22

## Context and decision drivers

An engineering control can inform a privacy requirement without satisfying it.
The parties may revise their catalogs, mappings and assessments independently.
Reviewers need to know both what is related **now** and what a particular
decision relied on **then**. Those questions require different reads.

[ADR 0013](0013-oscal-control-mappings.md) makes OSCAL Mapping Collection JSONB
authoritative. `MappingService._validate_sources` in
`apps/api/app/application/mappings.py` checks both sides against tenant Catalog
revisions and their control indexes. `_catalog_href` uses authenticated revision
exports. `SQLMappingRepository.update/delete` in
`apps/api/app/persistence/mapping_repository.py` replaces current members or
removes the collection. A collection ID, member row or concurrency token cannot
reconstruct the mapping relied upon after an edit or deletion.

## Proposed decision

**Product Owner direction (1, 6, 10, 14):** independent authorities keep separate
Catalog identities. Mapping validity follows exact revisions in those lineages,
not Git activity. Protect active citations from deletion, require review of
affected edits and preserve the complete relied-on Mapping Collection at native
AR publication (2, 3, 10). Decision 14 applies even to unrelated Catalog pairs
in the same document. Formal approval of this ADR remains pending.

### Keep one mapping authority

Retain ADR 0013 persistence, editing, validation, projections and export. Extend
provenance and snapshot retention, not the relationship vocabulary. Do not build
a parallel graph database, merge catalogs or represent mappings as pairs of
unqualified strings.

- For an explicitly selected, supported external Catalog, bind a dedicated
  tenant-local, read-only Catalog identity to its source lineage and index the
  exact document as an immutable revision using existing Catalog validation.
  This is a reference copy, not a transfer of authorship. Keep discovery separate
  from onboarding; prevent ordinary writes or unrelated imports into this lineage.
  Use explicit lineage selection after moves. Prefer a tenant-qualified managed
  binding on an imported Catalog over a new Catalog type. Guard every revision
  writer (including HTTP, CLI and seeds) before digest lookup, not just the UI.
  Only verified occurrences of this lineage can enter through onboarding.
  Require [0030 source access](0030-external-oscal-sources.md) and import
  authority. Do not grant other baseline or authoring uses implicitly.
- Keep `(catalog_id, revision_id, oscal_control_id)` within the authorized tenant.
  Many verified occurrences can bind to one revision. Preserve the occurrence
  and manifest selected at mapping authorship for each external side, distinct
  from the occurrence actually relied on by an assessor. Do not overwrite first
  import provenance or infer either occurrence from a latest pointer.
- In one protected transaction validate both indexes, side bindings and authority,
  save the standard document and refresh its relational projection. Keep origin
  metadata outside OSCAL. Preserve document and entry identity/version rules,
  source and target sets, relationship and rationale. Reverse only subset/superset
  for inverse display. No pairwise expansion of sets, transitivity, inferred
  equivalence, negative inference from absence or propagation of test status.
- Use ADRs 0002, 0012 and 0013 for compatible Trestle authoring and independent
  schema and integrity checks. Keep authenticated export URLs; a consumer needs
  access to those revisions. Do not promise portable bundles. External Mapping
  Collections remain publisher-owned originals. A supported read projection must
  resolve both sides unambiguously to pinned catalogs, preserve original hrefs,
  sets and direction, and label its authority. Unresolved or unsupported entries
  are inspectable, not usable joins. Do not silently import them as local edits.

### Revision eligibility on refresh

The [import path](../catalog-import.md) hashes the parsed document with sorted
object keys, not file bytes. Whitespace or key order alone can change the raw
hash without changing that digest. Array order and changed metadata can change
the parsed digest. This is not semantic equivalence. Validate before reuse;
require a proven tenant, registration, logical Catalog lineage and revision
binding. Never merge by title, UUID, control names, bytes or digest across
Catalogs. Organizations decide normalization and explicit relationships.

| Refresh result | Mapping consequence |
|---|---|
| Same lineage and same indexed revision, including formatting changes or a return to that revision | Eligible without reconfirmation. New commits, ARs, APs, SSPs and unrelated files do not mutate or invalidate the assertion. Recheck assessment scope separately. |
| New Catalog revision | Old assertion remains on old revision only. Show differences; require explicit review, selection and validated authoring against the new revision. No transfer. |
| Different authority or uncertain continuity | Stop automatic association. Require explicit source decision; separate identity for independent authority, even with identical bytes. |

Reuse `MappingWorkspace`, revision lists and `MappingControlPicker`. Add source,
lineage and occurrence labels, selection and authorized drill-down without typed
IDs. Distinguish revision export from original-byte download. Version mutable
selections separately from collections. Under ADR 0022, reject stale pins,
edits and deletes; advance the collection token for effective provenance edits,
not for discovery or same-revision refresh. Revalidate both sides on save.

### Distinguish relationship kinds

| Relationship | Required basis | Does not establish |
|---|---|---|
| Control to control | Directed Mapping Collection entry and exact side bindings | Applicability, implementation or legal equivalence |
| External project or assessed subject to local System | Separate authorized assertion with subject, System and scope | Same deployment from a name, URL or component |
| Implementation contribution to System, component and SSP | Existing durable binding and explicit SSP membership | A binding from a control map or evidence link |
| Observation or evidence to a reviewed item | Explicit scoped citation to the original occurrence and nested identifier | Evidence verification, participation or test coverage elsewhere |

Do not invent any missing relationship. A control-level comparison needs no
System binding. Where a new assertion type has no approved writer, omit that
write. A combined view joins only authorized sources and explains each step;
it owns no facts. Keep the existing Compliance Explorer's request scope and
page-local grouping unchanged (ADRs 0024 and 0026 are **Proposed**). Navigate
to a separate comparison and to authorized editors, not new Explorer mutations.

### Multi-pair collections: preservation is not assessment scope

**Confirmed Product Owner direction (14).** Pin one complete reviewed OSCAL JSON value per cited
collection per draft, with its canonical digest and side bindings. Capture on
explicit citation at the expected collection version; keep while referenced,
then promote the same copy into immutable protection atomically at publication.
Do not synthesize, split, rewrite or reconstruct the original from mutable
members. This is a protected input, not a second mapping domain or a general
edit history. Show the additional retention and access cost
before selection; prefer focused collections when that cost is unacceptable.

| Boundary | Required content or check |
|---|---|
| Documentary preservation | Keep the entire document, its identity, metadata and original hrefs. Protect **every** referenced Catalog revision, including unrelated pairs, with its exact external authoring occurrence and required document closure where applicable. Preserve bindings outside OSCAL. Do not retain unrelated projects, assessment chains, unfetched citations or other commits merely because they share a source. |
| Substantive reliance | Explicit allowlist per citation: collection, mapping and entry UUIDs, original direction, complete source and target sets, relationship, matching rationale, justification, relevant shared description/status, revision bindings and actual reliance occurrences. Only these selections inform the assessment. Never infer review of sibling entries. |
| Authorization | Require applicable native and document rights plus current access to **every** represented source and protected dependency at selection, publication, reuse and each historical read or export. Check both frozen and live inputs needed for validation. Never resolve historical access through today's collection membership. |

On revocation retain protected material but deny unauthorized access to the
complete document and inseparable views or exports. Prevent disclosure through
navigation, search, counts, previews, diagnostics, caches and derived views.
Never redact a historical original. Refuse new reliance if even an unselected
pair lacks required rights or closure. Independently authorized partial views
require a future architectural decision; introduce no separate access model.

### Working citation freshness

- Block deletion of an actively cited collection, mapping or entry, including
  removal through a replacement update. Require an explicit AR unlink first.
  Historical copies alone do not block live deletion. Protection of their
  dependencies does not depend on the live collection remaining present.
- Keep the AR expected token and current mapping write token distinct. On live
  change, revalidate under the gate against the reviewed selection. A change to
  a selected field, side, provenance or governing shared field makes affected
  citations stale until explicit review and re-pin or removal. Detect relevant
  edits even after reversion. Fail closed if impact cannot be established. A mapping command must
  not write an AR or silently acknowledge review on the assessor's behalf.
- An unrelated sibling edit or regenerated document metadata alone changes
  neither the reviewed copy nor the context key and needs no assessment review.
  Treat a collection token change as a recheck signal, not proof of impact.
  Reject stale mutation requests under ADR 0022; a retry after reload may use
  the existing reviewed pin. Explicitly adopting a different full copy changes
  the key, even if selected semantics match. Review all citations sharing that
  pin together. Never substitute a newer document on publish or replay.

**WP-S0 design obligation.** `MappingService._build_document` derives collection
`matching-rationale` from the first entry. Editing an unrelated first entry can
therefore change generated provenance. Classify which shared fields govern the
selected assertion and which changes merely reflect generation. Neither a full
document digest nor a comparison of final values alone establishes freshness.
Specify how to detect intervening changes (for example, the last affecting
revision per entry) without keeping a general edit history.

### Freeze context at native AR publication

1. Browsing is transient. A mapping edit is library work, not publication or
   System participation. A historical source comparison using today's mapping
   must say so; it is not evidence that the mapping existed at assessment time.
2. Working citations protect the reviewed inputs above. Recheck the selected
   assertion and its live eligibility without replacing the reviewed document.
3. When citing a native assessment, identify the exact immutable version, never
   a working record alone. Retain AR → one AP version → one SSP version → one
   baseline Catalog revision and consistent tenant/System (ADRs 0017, 0019,
   0020, 0029 §9; [relational integrity](../architecture/relational-integrity.md)).
   Do not substitute an external AP, merge baselines, widen scope or bypass
   objective, subject, statement, observation or evidence identity checks.
4. Freeze only the relied-on context as part of the [0032 AR version](0032-external-assessment-results.md).
   Include scope, exact local revision, original occurrences and dependency
   manifests, nested citations, full selected Mapping Collection documents and
   digests, selected entries, direction, rationale, authoring and reliance pins,
   interpretation inputs, output, rule version, confidence and limitations.
   Preserve available actor and time provenance without inferring missing actors.
   The native Observation and Finding carry the human assessment. There is no
   independently editable decision, context lifecycle or retroactive attachment.
5. Under ADR 0029's gate recheck tenant, actor, source rights, expected AR token,
   selection freshness, closure and bindings. Commit version, context and retention
   together or neither. A missing required input blocks publication. Read past
   facts solely from immutable copies and protected pins, never live joins.
   Corrections require explicit new authoring; comparisons remain separate.

## Consequences, alternatives and migration

This proposes a **narrow extension of ADR 0013's consequences** for PO approval:
retain copies at reliance, not a history of every edit. Deletion can release live
protection only; retained context still protects referenced revisions. Add
tenant-composite foreign keys, immutable snapshots and restricted deletion with
separate runtime-role tests. Do not retrofit origin, decisions or missing mapping
history onto prior publications. Show unavailable history explicitly.

Saving only a hash cannot reconstruct a deleted document. Full event sourcing
or replacing the native mapping store adds migration and synchronization risks
without solving a demonstrated gap. A separate external-member persistence model
would need evidence that read-only Catalog bindings cannot preserve revision
integrity or interoperability. Prove that binding first, including digest reuse.

## Acceptance criteria

- Map a real external control to a local requirement using human-readable
  selectors; verify exported OSCAL, direction, set membership and both pins.
  Repeat with duplicate IDs across independent repositories and multiple catalogs.
- Reject unauthorized or ambiguous joins, stale changes and out-of-scope native
  references. Race publication with edit/delete; no mixed snapshot or partial
  publication survives rollback. Preserve ADR 0022 conflict UX through the BFF.
- Exercise same bytes, reformatted bytes, changed metadata, changed AR only,
  genuine revision changes and authority replacement. Verify mapping eligibility,
  unchanged tokens on refresh and distinct exact reliance pins. Reject ordinary
  imports into managed lineages even on a digest hit.
- In a multi-source collection, test unrelated sibling edits (including first-entry
  rationale) and regenerated UUIDs/timestamps separately from selected relationship,
  rationale, justification and effective shared semantic changes. Verify relevant
  changes remain detectable after reversion, active deletion is blocked and explicit
  adoption of a different copy changes the key. Deny history/export after loss of
  even a sibling's read right. Offline, verify every side but mark only selected
  entries as relied upon.
- After refresh, release of working citations, deletion of the live collection
  and loss of upstream access,
  reproduce the original decision, selected entries, source bytes and limitations.
  Existing native exports remain unchanged. Show a new comparison separately.

## Implementation choices and deferrals

Specify continuity evidence after moves
and permitted reference-copy uses before onboarding. Follow
[ADR 0032](./0032-external-assessment-results.md) for publication identity and
separation of duties. Defer generic mapping import, new
System/implementation assertion workflows, general
Profile Resolution (ADR 0016) and automated mapping or reassessment.
