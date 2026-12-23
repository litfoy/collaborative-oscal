# ADR 0032: External Assessment Results and governance interpretation

- **Status:** Proposed
- **Date:** 2026-12-22

## Context and evidence

Engineering teams report checks against technical targets. A governance reviewer
asks whether those checks address a particular requirement, for which system,
over what period and with what limitations. The publisher's finding, the tool's
check outcome and the reviewer's answer can legitimately differ.

**Implemented baseline.** [ADR 0023](0023-assessment-result-rest-import.md)
creates an editable draft for one supported native OSCAL 1.2.1 result against
an exact local AP version. See `AssessmentResultService` import logic in
`apps/api/app/application/assessment_results.py` (`_map_import_document`,
`_validate_imported_working_state`, `_match_existing_import`) and the unsupported
field, mismatched AP, replay and publication cases in
`apps/api/tests/test_assessment_results.py`. Native import is not an archive.

**Decision drivers.** The [compatibility probes](../architecture/assessment-results-compatibility-probes-2026-11-17.md)
distinguish structural validity from local integrity. External producers can
encode several technical outcomes with the same OSCAL target state. Native
publication currently deduplicates normalized OSCAL alone; that cannot identify
which external inputs a human used. Neither problem calls for a second editor.

## Proposed decision

**Product Owner direction (3, 4, 8, 9, 11, 13):** generic inspection, versioned
producer readings and a human assessment in the existing native lifecycle,
including compound AR identity, atomic publication and historical replay.
The encoding and persistence mechanisms remain proposals. See the pending
amendments to [0020](0020-assessment-results.md) and
[0029](0029-alpha-authorization-types-provenance.md); no activation is implied.

### Read the external record without adopting it

Use [0030](0030-external-oscal-sources.md) occurrences and a read-only projection,
not a second editable AR aggregate. Keep validation, reference extraction and
compatible Trestle reuse behind `packages/oscal`. Keep original metadata, extensions,
results, observations, findings, targets, evidence and links intact. Show distinct
results separately; never flatten to one, generate missing identities, rewrite
`import-ap`, fabricate a local AP or silently discard fields to fit an editor.

Distinguish declared model/schema validity, reference integrity, supported
interpretation and native import eligibility. Follow only pinned, permitted edges
from AR to AP, SSP and supporting artifacts. Resolve nested IDs within the proper
scope; a target of type `objective-id` spelling `CNSC-65` is not by itself a
Catalog control reference. Require a documented reference chain or a separately
identified, reviewed association. Show missing, ambiguous, unsupported and
out-of-scope targets as such. Allow partial inspection with warnings, not a
resolved assessment claim. Never fetch cited evidence or execute checks.

Keep the native scope and import rules of ADRs 0017, 0019, 0020 and 0023, including
strict reverse mapping, tenant-scoped replay/conflict checks, historical scope,
UUID integrity, draft-only creation and validation before publication. External
reads neither reserve native import identities nor grant a conversion path.
Forcing external files through REST import would reject legitimate foreign pins
or require inventing local context. Relaxing import would weaken every caller.

### Present three distinguishable records

1. **Publisher record.** Display original finding state/reason and target type,
   observation method, times, subjects, reviewed scope, evidence references and
   provenance. Distinguish declared from verified scope, linked from inspected
   evidence, and absent confidence from low confidence. Preserve producer-supplied
   confidence with its scale and source; do not synthesize a score.
2. **Technical reading.** A versioned, opt-in producer interpretation must cite
   the supported producer contract, exact field, namespace, value and relationship
   to a check. Present `pass` and `fail` as reported outcomes only; `no-result`
   reports no usable result and `no-check` reports no check, neither a pass nor
   a failure. Do not infer why, non-applicability or even execution from absence.
   Show raw values alongside labels. Absent, unfamiliar, conflicting or ambiguous
   data remains unknown or disputed; preserve all observations, never force a
   single status. Without a verified rule show source values only. Producer
   extensions are never prerequisites for standard OSCAL inspection.
3. **Human judgment.** An authorized assessor authors a local Observation and
   a distinct Finding with rationale against the local scope. Show relevance,
   mapping if used, and limitations. A technical pass may be insufficient.
   Neither a mapping nor a tool creates a Finding, determines implementation
   status or expresses a legal conclusion. No proprietary decision aggregate.

### Initial producer scope

Use a small tested rule in the OSCAL adapter, not a plugin system or producer
fields in the assessment domain. For the reviewed [Compass Lab producer](https://github.com/oscal-compass-lab/cncf-compliance/tree/4eaf57734e321dc06f1ca28d7b3e7c390dc676f7/scripts),
`assess_project.build_results` and `trestle_api.finding` distinguish:

| Observation `result` | Published state / reason | Supported Privateer reading |
|---|---|---|
| `pass` | satisfied / pass | Reported positive outcome only |
| `fail` | not-satisfied / fail | Reported negative outcome |
| `no-result` | not-satisfied / other | No decisive result; cause not established by this value |
| `no-check` | not-satisfied / other | No mapped check reported, not failure or exemption |

Require the supported producer shape and `result` namespace
`https://oscal-compass/compliance-trestle/schemas/oscal/cd`. Trace Finding to
Observation by UUID, `assessment-rule-id` and namespaced `idref` to the pinned
Component Definition rule/check pair and control requirement, and check actual
scope and Catalog membership. The producer puts a control spelling in an
`objective-id`; this association is producer evidence, not generic OSCAL target
resolution. Generated rule/check numbers may shift. Preserve raw properties,
namespace, evidence and confidence, including the origin of any report-derived
detail; retain a relied-on report as an input. Display untrusted markup inertly.
Missing support falls back to generic display; disagreement is visible, not
resolved by precedence. Freeze the exact rule version, output and limitations.
Only verified `cncf-compliance` conventions are initially supported beyond
generic inspection. An unknown or disputed record may be cited as such, never
as a confirmed technical outcome. Derive supported readings from pinned inputs
on the server, not a client label. Never promote them to human conclusions.

### Native working evidence

Use the pinned local SSP baseline, published AP scope and actual AR reviewed
controls. A local Finding targets an in-scope statement or objective and cites
at least one local Observation. Preserve method, explicit AP subject, UUID and
related-observation checks. A foreign subject is not a local component.

Bind a structured selection to the local Observation and evidence resource UUIDs
in protected AR working state. Identify the external manifest, occurrence,
document and result UUID, item kind and nested UUID, plus any selected mapping
and interpretation. Check uniqueness in scope. Never follow list positions,
UUID reuse after removal, or a current upstream pointer. Require explicit
relinking on replacement. Recheck access, closure, identity and mapping freshness
at save and publication. Preserve valid older pins across refresh; surface
corrections and require explicit adoption. Block stale or ambiguous reliance.
`update_result` replaces `working_data`; evidence UUIDs alone cannot preserve
intent. Require a binding-aware round trip for bound drafts: compare the submitted
binding set against persisted state under the AR token. Reject omissions,
unknown bindings, reassignment or parent removal without explicit authorized
replacement/removal. Validate unchanged links too. Reject incompatible clients
rather than dropping or guessing links. Change protection and effective AR
content together, advancing the token once even for binding-only edits. Keep
ordinary unbound writes and ADR 0023 import/replay compatible.

**Revocation and recovery — implementation design obligation.** Losing source
access does not unlink evidence. Keep bindings and all applicable retention
obligations, including [complete reviewed collections](0031-cross-source-context.md).
Deny the affected editor protected content, inseparable views and publication
or reuse without the required rights. Never treat an inaccessible or omitted
binding as consent to remove or replace it.

Before enabling working citations, define an explicitly authorized recovery,
reassignment or unlink procedure so a draft cannot become permanently blocked.
WP-S0 must account for this case; review the mechanism and permission assignments
before WP-S6. No administrative bypass, implicit evidence access or detached
writer. Any binding change uses the protected native AR command and expected
token; release only obligations actually ended, never historical protection.

Until atomic contextual publication is available, reject publication of bound
drafts on every server path, including retries. Do not disable ordinary native
publication or rely on a hidden button. Fence incompatible writers before
accepting the first binding.

Serialize native `relevant-evidence` as `#resource-uuid` to local back matter
with meaningful title and description. Optional resource `rlinks` must pass the
existing absolute HTTP(S) rules; no secrets, `trestle://` links or invented
resolvable endpoints. Keep operational bindings and authorization outside OSCAL.
Export the immutable native document as stored. Explain that native JSON alone
does not transfer the protected context. Re-import under ADR 0023 remains a
subset-checked draft or existing replay, not restoration of provenance, authority
or publication. Never infer a trusted citation from text, URI or UUID.

### AR publication identity and atomicity

Only AR publication consumes this evidence. Do not change SSP or AP digests,
identities or pins. Preserve `AssessmentResultService.create_version` validation,
Trestle serialization and normalized `content_sha256` (blank root UUID,
last-modified and version). Keep import source digest and ADR 0029's future
full stored-document hash separate. Decision 9 fixes AR lookup and uniqueness
as **tenant + AR aggregate + normalized native digest + external context key**.

| Digest | Input and purpose |
|---|---|
| External raw | Exact file bytes; verify the original, not authority. |
| Parsed Catalog | Canonical parsed value; revision reuse within one lineage only. |
| Native import source | Submitted document before reverse mapping; ADR 0023 replay with source UUID. |
| Normalized AR | Native content with the three volatile values blanked; retained independently. |
| External context | Versioned canonical relied-on facts below, not the entire acquisition. |
| Future ADR 0029 `document_sha256` | Complete stored native JSON including volatile values; not the reuse key. |

#### Proposed deterministic context v1

Use the literal `none` only for verified absence of reliance, including existing
context-free versions regardless of assessment type. Never infer absence from
missing or corrupted data. Otherwise use `v1:sha256:` plus lowercase SHA-256 hex
of a domain-tagged, versioned UTF-8 JSON object. No nullable uniqueness or
empty-context alias. Include **only**:

1. Exact native System, SSP/AP version and baseline revision pins; associations
   from local Observation/resource IDs to external source, commit/object format,
   path, raw hash, document/result and typed nested identities. Bind each to the
   [0030](0030-external-oscal-sources.md) selected closure digest including
   resolution policy, dependencies, fragments and explicit gaps. No unrelated
   discovery inventory. A different relied-on occurrence is a different input.
2. [0031](0031-cross-source-context.md) reviewed full collection digest and
   identity, all side bindings and protected dependency digests, selected entry
   facts, mapping authorship and actual reliance occurrences. Never hash the
   current live document in place of the reviewed one.
3. Relied-on publisher facts, evidence/report pins, interpretation mode, rule ID
   and version, derived values, confidence with scale, disputes and limitations.
   Preserve source text and relevant observation times; no localized UI labels.

Use the existing canonical JSON convention (recursive sorted keys, compact
separators, unescaped Unicode, no non-finite numbers). Use canonical lowercase
UUID strings, exact source strings and opaque path identities. Require a closed
schema: omit absent optional fields, forbid implicit null/default substitution,
duplicate keys and duplicate set members. Sort unordered sets by canonical
member bytes; preserve ordered arrays and all original document order semantics.
Use integers or exact strings for projected quantities, not floating point
rounding. Keep complete frozen values behind every digest. Exclude acquisition
and retry times, cache and storage IDs, current grants, tokens, freshness markers,
requesting publisher, newly allocated AR version ID and generated audit fields. Preserve audit
facts separately. Freeze the encoding version with each reviewed input; never
silently recanonicalize old inputs on upgrade. Require golden vectors and an
explicit transition policy before introducing another encoding.

#### Publication transaction

- In the gated native command re-read and authorize the actor, native pin and
  complete protected source set. Check expected AR token, mapping freshness,
  closure, native validation and applicable participation rules **before reuse**.
  Derive the key from trusted working state. Verify any hit against the immutable
  payload and dependency set; reject mismatches. An identical pair, including
  A→B→A, returns the original version, publisher if recorded, context and
  applicable determination without event, allocation, actor change or token bump.
  An unseen pair, even context alone, gets a fresh row ID, OSCAL root UUID,
  last-modified and next native document version; preserve nested identities.
  Allocate in deterministic aggregate order, not wall-clock order (see
  [TD-OLD-01](../../TECHNICAL_DEBT.md)); advance the AR token exactly once.
- Prefer an immutable context payload on the version with tenant-qualified,
  deletion-protected dependency references. Enforce exactly one matching payload
  for a contextual version and none otherwise, not just a unique child FK.
  Enforce both directions at commit: bound working state cannot publish as
  `none`; a contextual key requires its complete sealed payload and exact
  dependency membership. Protect payload, keys and references against additions,
  changes or deletion. Commit draft token advance, new version, context and
  retention once in the same transaction or roll everything back. Never fetch
  during publication. Stale requests conflict; retry only known rollbacks under
  the existing command policy. Never acknowledge uncertain commits as success.

An independently versioned context per reused native snapshot would make a
version URL, publication event and future determination ambiguous. Embedding
operational hashes in OSCAL would distort interchange; a hash alone cannot
reproduce inputs. Accept additional native versions instead.

### Compare history, not inferred system changes

Display the reporting repository commit, assessment interval, retrieval time and
assessed repository/build/deployment revision as different facts. Require explicit
source evidence for the latter; otherwise display “unknown”. Never identify the
assessed commit from the reporting commit or assessment time.

Compare two explicit manifests. Show scope, subject, check/rule version, evidence,
document identity and mapping changes separately. Match only unambiguous stable
check and target identities with comparable scope and interpretation. Regenerated
UUIDs, list positions, titles and equal totals are not matching keys. Report
unmatched, added, removed or non-comparable items rather than false transitions.
Show unchanged outcomes where demonstrated. A newer interpretation is a labelled
new view; preserve the old reading and decision. Never rerun a check or reassess.

## Authorization, personal participation and historical limits

[ADR 0029](0029-alpha-authorization-types-provenance.md) is Approved, not fully
activated. Apply §§2–7 and 9–11, including active membership, exact AP-version
assessor grants and additional System authority for self/legacy AR work when
activated. Its §5 rejects native import on `independence_claimed` pins. Do not
use projections, copied conclusions or attachments as an independent publication
shortcut. No such external contribution path is proposed. Mere browsing and
library mapping do not change a System's participation history.

Keep the authenticated retriever, local mapper, reviewer, publisher, Git author,
committer, tool, OSCAL party and assessed contributors distinct. Missing external
history is unknown, not proof of independence. Git metadata, signatures, names,
emails or shared demo identities do not prove personal participation or absence
of conflict. Do not synthesize journal events, complete coverage or change frozen
actor sets and determinations. Even future verified account bindings need scoped,
time-bounded assurance, revocation and alias handling; they cannot establish
historical completeness retroactively. ADR 0029's internal `verified` is not an
attestation about external actors. Deny independent reliance without a separately
approved policy; retain conflict precedence and fail closed on incomplete history.

Before activation require current native write authorization, active membership,
source access and a server-derived `legacy_unclassified` pin for this workflow.
The shared demo proves neither personal independence nor organizational
accountability, complete participation, active `self_assessment` classification
or eligibility for independent publication. After activation
apply the approved matrix and type restrictions, not a fallback to tenant write.
Never infer source access from an assessor grant. Apply current source policy
also to exports and historical reads.

Keep citation changes inside the native AR command and effective content diff,
including context-only and reverted edits. They are assessment work, not
implementation activity. No detached attachment writer, new System subject or
second publication event. Classify protected columns and register every writer
for coordinated activation. Constrain supporting reference writes to the same
tenant, parent, actor context and command; deny independent runtime mutation.
Include them in the guard and privilege review before activation. Under active
capture record effective AR editors and one publication per version insert;
no event for reuse. Preserve the cut-off, actor-set and current-request checks
of ADR 0029. The [journal foundation](../architecture/participation-journal.md)
does not capture operational work; pre-activation gaps remain permanent.

## Consequences, migration and acceptance criteria

Keep projections rebuildable, unlike frozen readings. Before migration obtain
human approval of the amendments. Fence old API, CLI, seed and nested writers
before accepting bindings. Preflight duplicates, pins, guards and version order.
Give existing context-free rows the explicit no-context key without rewriting
historical JSON, inventing actors or altering import replay. Establish non-null
compound uniqueness before retiring the narrower AR digest constraint; switch
all lookups, retries and writers together under the fence. No mixed deployment.
Reject lossy downgrade once contextual versions exist. Test separate runtime
grants and restore. Producer rules require independent fixtures and maintenance.

Restore without Git: verify raw bytes, manifests and every required edge, all
mapping copies and revision pins, native documents, recorded readings and the
stored encoding's context key against exactly the protected references. A missing
dependency, unsupported verifier or mismatch prevents a verified view. Never
substitute today's mappings, fetch upstream or rerun newer rules. Reauthorize
before display. Digests do not authenticate a backup; protect its provenance.

- In the actual GUI initiate a real public Git fetch, discover completed files,
  choose Jaeger or another verified project, inspect the genuine AR and trace
  a supported technical control to a local requirement through an explicit
  Mapping Collection after onboarding its Catalog. Use searchable selectors,
  not typed IDs or JSON. Cite the real result in a native Observation, author a
  distinct Finding and publish. Refresh through real authenticated Git acquisition;
  reproduce the earlier version, bytes, mapping, interpretation and limitations
  even after a live mapping change. No mock or manufactured status transition.
- Compare two authentic pins, including a no-change or non-comparable case.
  Reproduce offline from the same retained, digest-verified manifests without a
  mocked connector. Offline replay is not proof of live acquisition. If the
  control link cannot be substantiated, do not present it as a finding match.
- Exercise all four producer values, unknown values, inconsistent observations,
  unavailable evidence, missing AP, duplicate IDs, scope changes, unauthorized
  reads and attempted writes. Verify unchanged native import rejection/replay,
  no independent publication bypass and no mutation after refresh.
- Prove context-only changes, exact retries, A→B→A, old client updates,
  revocation, mapping races, rollback, same-second publishes, legacy reuse,
  missing or extra context, protected deletion and native export/re-import.
- Revoke one editor's access mid-draft. Verify no disclosure, silent unlink,
  replacement, publication or reuse; deny unauthorized recovery. Demonstrate
  authorized recovery and revalidation without losing other retention obligations.

## Product Owner decisions and deferrals

Decision 9 fixes compound identity. Review the v1 schema and test vectors,
export disclosure, reliance thresholds, producer fixtures and attribution limits
before enabling the writer. Independent reliance requires separate policy and
activation. Exclude external account binding, assessment engine execution,
plugin frameworks, automated reassessment and automatic compliance conclusions.
Defer managed evidence.
