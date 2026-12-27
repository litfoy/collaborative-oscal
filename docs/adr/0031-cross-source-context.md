# ADR 0031: Cross-source relationships and historical assessment context

- **Status:** Proposed
- **Date:** 2026-12-22
- **Proposed revision:** 2026-12-27
- **Related proposals:** [ADR 0030](0030-external-oscal-sources.md), [ADR 0033](0033-git-authoritative-oscal-document-storage.md) and [ADR 0034](0034-git-repository-architecture.md)

## Revision scope

The repository export labels the original ADR “Proposed”. The Product Owner
handover records prior approval of the earlier decisions. The status above
applies to this revision. Historical status reconciliation remains separate.

This revision changes the earlier restriction of mapping applicability to
individual Catalog lineages. The Product Owner now requires one normative
mapping to apply across all verified identical occurrences within the
organization. Preserve distinct source identities, exact revision bindings
and protected assessment context. The comparison algorithm remains a proposal.

## Context and decision drivers

An engineering control can inform a privacy requirement without satisfying it.
The parties may revise their catalogs, mappings and assessments independently.
Reviewers need to know both what is related **now** and what a particular
decision relied on **then**. Those questions require different reads.

In the pre-migration implementation, [ADR 0013](0013-oscal-control-mappings.md) makes OSCAL Mapping Collection JSONB
authoritative. `MappingService._validate_sources` in
`apps/api/app/application/mappings.py` checks both sides against tenant Catalog
revisions and their control indexes. `_catalog_href` uses authenticated revision
exports. `SQLMappingRepository.update/delete` in
`apps/api/app/persistence/mapping_repository.py` replaces current members or
removes the collection. A collection ID, member row or concurrency token cannot
reconstruct the mapping relied upon after an edit or deletion.

## Proposed decision

### Catalog identity and source provenance

The earlier Product Owner direction (1, 6, 10, 14) keeps independent publishers
and their Catalog histories distinguishable. Share normative mappings across
proven identical content. Continue to protect active citations, review affected
edits and preserve complete collections at native Assessment Results (AR)
publication (2, 3, 10). Decision 14 still covers unrelated Catalog pairs in
the same collection.

Apply the organizational convention within a tenant. Never infer permission
to compare across tenants. Distinguish three concepts:

| Concept | Meaning |
|---|---|
| Catalog lineage and revision | The tenant-local Catalog identity and immutable revision to which an authored mapping refers. |
| Source occurrence | A specific document in a registered source at a full commit and path, including its original bytes, digest and required dependencies under ADR 0030. |
| Identity group | A derived set of verified identical Catalogs for navigation and shared mapping use. It conveys no ownership or access rights. |

A group may change on refresh. Never use a mutable group identifier in place
of an authored revision or an occurrence selected for assessment.

### Comparison and diagnostics

Compare validated Catalogs from the relevant selected repository states.
Use the root Catalog UUID, distinct from the application Catalog ID and
nested UUIDs. Compare each candidate directly with the pinned document.

| Root UUID | Content comparison | Result and action |
|---|---|---|
| Same | Original bytes identical | Group and apply the same normative mappings. |
| Same | Original bytes differ | Report an identity conflict as an error. Do not share through the conflicting comparison. |
| Different | Identical after excluding only the root UUID | Group, share the mappings and report a UUID mismatch as a warning. |
| Different | Other differences remain | Keep separate. Explicit control mappings between the Catalogs are permitted. |

Show warnings and errors to all authorized users of the affected sources,
including in grouped Catalog and mapping views. Show the repositories and
revisions involved. Filter before grouping, counts, search and diagnostics.
Never disclose a restricted source through a visible group's membership.

**Proposed procedure for complete JSON files.** Check original length, digest
and byte equality first. Different UUIDs necessarily change the bytes. For
that case only, compare copies with the root `catalog.uuid` value replaced
by the same marker. Locate the JSON value structurally and preserve every
other byte. Reject ambiguous input. Never rewrite a stored original or
normalize nested UUIDs, metadata, array order or Control text.

This strict proposal treats formatting-only changes under the same UUID as
a conflict for cross-source sharing. The existing [import path](../catalog-import.md)
may still recognize the same parsed revision. Keep both findings visible.
Confirm the formatting policy before implementation. Where original bytes
or a complete supported representation are unavailable, report comparison
as unverified and withhold automatic sharing. Do not fabricate original bytes.

### One mapping authority

Keep the standard OSCAL Mapping Collection as the sole authority for the
authored relationship. Retain the validation, member projection, editing and
export rules of ADR 0013. JSONB remains authoritative until an approved
cutover under ADR 0033. After cutover, Governance Git holds the complete
application-managed document revision. Shared applicability is derived and
does not create additional collection entries or rewrite their original hrefs.

Apply the following rules to each mapping:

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
- Validate both indexes, side bindings and authority. Expose the saved
  document and refreshed member projection as one consistent outcome.
  Retain the current transaction until cutover. After cutover, require
  verified revision bindings under ADR 0033 without assuming an atomic
  transaction across Git and PostgreSQL. Keep origin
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

### Shared applicability and refresh

A user selects two Catalog revisions as the source and target of a mapping.
The entries describe relationships between specific Control sets. The
existence of a mapping between Catalogs does not assert that the Catalogs
are identical or that their entire contents are equivalent.

Apply an existing mapping to every authorized, verified identical occurrence
on either side without requiring another mapping. Check the original binding,
candidate content, exact Control membership and source rights on each side.
Keep the original direction, complete sets, rationale and relationship.
Do not infer eligibility through a chain of mappings or group membership.
A UUID mismatch alone does not disqualify an otherwise identical Catalog.

**Example.** A local collection maps Team A's CNSC-188 at A1 to a local
requirement. Team B publishes the same Catalog at B1. The user sees the
mapping when browsing B1 without creating a second entry. If an assessor
uses B1, preserve A1 as the authoring occurrence and B1 as the actual
reliance occurrence. No observation, finding or test result transfers
between teams. Team C with the same content except for its root UUID receives
the same mapping and a visible warning.

| Refresh result | Effect on current use |
|---|---|
| New commit with unchanged Catalog bytes, including changes to unrelated files, APs, ARs or SSPs | Reuse the assertion. Record the actual occurrence selected for reliance and recheck assessment scope. |
| A separately verified identical occurrence appears or returns | Apply the existing mapping without recreating it. Preserve all prior pins and any UUID warning. |
| A changed Catalog no longer matches the authored revision | Stop shared use for that occurrence. Require explicit review and validated authoring before applying the relationship to changed content. |
| Required Control disappears or a side cannot be resolved | Exclude the entry from current applicable results. Keep it inspectable with a diagnostic. This alone does not block repository synchronization. |
| Source is replaced, moves ambiguously or lacks verified continuity | Require an explicit source decision before reuse. Re-establish authorization and verify identity independently. Never transfer lineage automatically. |

For example, if B2 removes CNSC-188, the assertion authored against A1
remains intact. B2 cannot use it, even if a different Control has a similar
title. A later reappearance of the ID alone cannot restore applicability.
Historical reliance on B1 continues to use the protected B1 bytes.

Keep current eligibility separate from working citation freshness and
historical replay. When shared applicability is relied upon, protect both
the authored and actual occurrences, the comparison rule and version,
the inputs, outcome and relevant diagnostics. Verify them on replay
without applying a newer grouping rule retroactively. Other members of a
display group do not become assessment inputs merely by appearing there.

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

### Multi-pair collections and assessment scope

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

**Existing WP-S0 design obligation (deferred, no activation).** `MappingService._build_document` derives collection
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

Protect the reviewed collection and the revisions actually used, independently
of the live document and its Git history. A Git commit alone cannot identify
which entries a reviewer selected or which identical occurrence they used.
Deletion can release live protection only. Keep tenant-qualified references,
immutable snapshots and restricted deletion with separate runtime-role tests.
Never retrofit missing origins, comparison outcomes or mapping history onto
prior publications. Identify unavailable history explicitly.

Shared use avoids duplicating normative assertions across engineering teams.
It requires reproducible comparison and authorization of original and actual
sources. A digest alone cannot reconstruct a deleted document. Do not create
a second mapping store or infer a new assessment decision from Git activity.

## Acceptance criteria

These criteria cover the full relationship and assessment design. They do
not expand the initial repository increment, change 29.1c4a or 29.1c4b, or
activate any work package.

- Verify all four comparison outcomes, including the warning for a changed
  root UUID and the error for conflicting bytes under the same UUID. Test
  altered nested UUIDs, metadata, formatting and missing original bytes.
- Author once against A1 and demonstrate reuse at B1 on either mapping side.
  Verify unchanged collection content, exports and authoring pins. Remove
  a Control at B2. Verify that only affected uses disappear, the refresh
  succeeds and historical B1 reliance remains reproducible offline.
- Verify that a third occurrence cannot bridge a failed comparison. Revoke
  access to one source and check grouped results, counts and diagnostics
  for indirect disclosure. Never propagate external test outcomes.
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

Confirm the comparison representation and formatting policy, treatment of
split models and handling of conflicts involving several sources. Define
continuity evidence after moves and permitted reference-copy uses before
onboarding. Follow
[ADR 0032](./0032-external-assessment-results.md) for publication identity and
separation of duties. Defer generic mapping import, new
System/implementation assertion workflows, general
Profile Resolution (ADR 0016), automatic creation of new mapping assertions
and automated reassessment.
