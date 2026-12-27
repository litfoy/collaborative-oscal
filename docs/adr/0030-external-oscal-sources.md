# ADR 0030: External OSCAL sources and read-only Git integration

- **Status:** Proposed
- **Date:** 2026-12-22
- **Proposed revision:** 2026-12-27
- **Related proposals:** [ADR 0033](0033-git-authoritative-oscal-document-storage.md) and [ADR 0034](0034-git-repository-architecture.md)

## Revision scope

The 27 December export labels the original ADR “Proposed”. The Product Owner
handover records prior approval of the 23 December decisions. The status above
applies to this revised text. Reconciliation of historical status is separate.

The Product Owner approved Option F and incremental migration strategy B on
24 December 2026. This draft revises the external acquisition and storage
assumptions of 22 December. It preserves the earlier source protection and
historical replay obligations. It does not change the approval status of the
earlier decisions or authorize implementation.

[ADR 0033](0033-git-authoritative-oscal-document-storage.md) assigns document
authority. [ADR 0034](0034-git-repository-architecture.md) defines repository
types, local workspaces and Git operations. This record governs access to
external sources, including the handling of untrusted content, provenance,
selection, retention and replay. Its upstream write prohibition applies to
Technical Repositories. Governance remote operations fall under ADR 0034.

## Context and decision drivers

Engineering teams already publish completed OSCAL documents in Git. Governance,
security, privacy and audit teams need to inspect the same material without
becoming Git operators or asking engineers to restructure a Trestle workspace.
Collaborative OSCAL must remain a standalone, self-hosted, non-commercial FOSS
application. A disappearing repository must not invalidate an assessment.

The [architecture overview](../architecture/overview.md) requires publisher
independence and source fidelity. [Catalog import](../catalog-import.md) already
distinguishes raw and parsed digests. Neither a canonical JSON digest nor an
OSCAL UUID identifies the repository, revision and bytes actually inspected.

## Proposed decision

**Product Owner direction (2, 5, 7, 8, 12, 13):** selective retention, library-first
Trestle integration and authorized tenant-wide visibility of approved public
sources. Both live acquisition and offline replay are required. How to enforce
these decisions remains proposed.

### Technical Repository boundary

Engineering teams control their upstream repositories. The application may
fetch and materialize an exact revision in a tenant-local Technical Repository
working copy. Local writes needed for synchronization are permitted. Enforce
read-only upstream access in the Technical Repository service and Git adapter.
Never author, commit or push team content, install hooks, require publisher
manifests or change the publisher's layout.

External acquisition remains optional. A tenant can operate without registering
a Technical Repository. Reading an available local selection requires neither
an upstream connection nor an external Git server. Local Git may be required
for the Governance Repository and for synchronized technical workspaces.

PostgreSQL retains source registrations, authorization, selections, application
relationships and decisions. Publishers retain authority over external originals.
Registration, synchronization, indexing and evidence retention do not transfer
authorship or create an application-owned Governance document. Preserve the
independent [authorized Catalog import](0010-catalog-import-http-adapter.md) path.

### Acquisition and initial scope

Start with authenticated, explicitly requested acquisition by the application.
Access approved public HTTPS Git repositories anonymously. Authorization of
the initiating user and authentication to the upstream are separate concerns.
The initial external-source policy excludes private upstreams and credentials.

The proposed first increment discovers and validates completed, supported
OSCAL Catalog JSON documents. Support standalone documents and documents in
verified Trestle workspaces. Report unsupported or incomplete layouts separately.
Other OSCAL models may coexist in the same repository without being imported or
treated as invalid Catalogs. Generic external Assessment Results (AR) inspection
and the versioned [Compass Lab reading](0032-external-assessment-results.md)
remain part of the wider design, outside this first increment. Retain separately
selected reports only as inert evidence.

### Refresh and visibility

The Technical Repository service prepares an isolated candidate at the resolved
commit. The Validator Service coordinates validation through the OSCAL adapter.
Separate the fetched candidate, the validated view available for browsing and
the explicit selection used by a mapping or assessment. A new fetch alone
changes neither the visible view nor an existing selection.

**PO decision, 2026-12-27.** Activate the entire supported Catalog set
within the configured scope of one Technical Repository commit atomically.
A single invalid in-scope Catalog prevents activation of the whole candidate.
Never mix Catalogs from different commits or silently drop a failing Catalog
from the validation set. Unrelated OSCAL models are outside this first check.
A failed initial refresh leaves no validated view. On a subsequent failure,
preserve the current validated view and report its commit, age and the error.

Capture the expected generation of the visible repository view before fetch,
including a defined initial state when no view exists. Under the installation
gate, compare it with the current generation. Atomically bind the complete
validated view and advance its generation on replacement. Reject stale
activation even when the registration and permissions remain unchanged.
A stale attempt must never restore its starting view over a newer one.
Version explicit mapping and assessment selections independently.

A Control removed from an otherwise valid Catalog may leave a mapping
unresolved. Report the affected mapping separately and exclude it from current
applicable results. Preserve historical bindings and never redirect the
mapping to a different revision during refresh.

### Identity and repeatability

1. Give each registration a stable tenant-local source ID, transport, approved
   repository locator and permitted roots. Record the observed origin on each
   acquisition. A URL is not durable identity: replacement or repointing requires
   a new registration, not silent continuity. A project label is navigation only.
2. Resolve a requested ref once to a full commit ID with object format. Read only
   that tree. Record ref, commit, acquisition time, initiating actor and policy
   version. Identify each occurrence by tenant, source, commit and exact repository
   path; retain original bytes, length and SHA-256, declared model/version, UUID
   and metadata where present. Keep parsed digests separate. A move, reused UUID
   or matching bytes is not proof of lineage or common authority.
3. Discover supported completed documents by content, not required filenames,
   directory conventions or optional properties. Record an immutable manifest of
   selected roots and their transitive required dependencies: original href,
   referring occurrence, resolved occurrence and fragment, or explicit diagnostic.
   Distinguish required imports from citations and unfetched evidence. Bind the
   manifest digest to a versioned deterministic encoding of origins, pins, paths,
   byte digests, edges, gaps and resolution policy, not retrieval time. Preserve
   validation and projection versions separately. A new resolution is a new
   manifest, not a repair to historical context.
4. Refresh explicitly. Reuse identical pins and manifests idempotently; distinguish
   occurrences without archiving every commit. Recheck bytes on reuse; a
   mismatch at an identical occurrence is an integrity error. Show added, changed,
   missing and unsupported documents before selecting a new current view. Never
   move a historical reference. Concurrent stale selections fail under ADR 0022.
5. Distinguish an unavailable source, incomplete closure, unsupported version and
   invalid content. Allow labelled inspection of available material, never a claim
   of resolved scope through a gap. Reject operations requiring a missing edge.
   Failed attempts cannot replace the last usable selection. Show its age and pin,
   not a claim that it is current. Disabling a source stops fetches, not retention.

### Catalogs shared across repositories

If two teams publish identical Catalogs, keep both occurrences even when the
Catalog Explorer groups them and a single normative mapping applies to both.
Record the occurrence selected at authoring separately from the one actually
used in an assessment. Shared applicability never transfers implementation
status, evidence or authority between teams.

Show UUID mismatches and identity conflicts to all authorized users of the
affected sources. Apply source checks before grouping or reporting counts.
Matching UUIDs with conflicting content prevent automatic consolidation.
The comparison rule and the amendment to the source-specific mapping rules
belong in [ADR 0031](0031-cross-source-context.md).

### Selection and retention

A working copy is a replaceable operational cache. Bound its scope, lifetime
and storage use independently of the retention obligations below. Do not retain
an unrestricted clone or its ancestors indefinitely as a side effect of
selecting one file. Local branches, remote availability and ordinary Git
garbage collection provide no guarantee of historical preservation.

Combine all obligations. A single mutable status or last access time cannot
represent them.

| Basis | Entry and release |
|---|---|
| Discovered | Temporary bounded inspection only; expire unless promoted. No permanent inventory of intermediate revisions. |
| Selected | Explicit project, document or revision selection under configurable organizational policy. Replacement or expiry releases only that obligation. |
| Actively referenced | Protect onboarded copies, live mapping provenance, relationships and working AR citations until safely unlinked or replaced. |
| Historically relied upon | Publication atomically protects immutable inputs throughout its retention obligation. No expiry while the publication survives; no new deletion right. |

Propagate each obligation through required dependencies, originals, resolutions,
interpretations and mapping copies. Promote before temporary inputs expire or
require reacquisition of that exact pin. A remote citation alone cannot preserve
evidence. Refuse reliance requiring unavailable bytes. Publication adds protection
independent of the draft. Refresh, deregistration and revocation never cancel
other obligations. Keep retired source identity; stop fetches and enforce current
access independently of preservation.

Share identical bytes only within a tenant after length, digest and equality
checks. Never authorize by blob ID or merge occurrences, licenses or policies.
Collect only unreachable data: serialize final reachability checks and deletion
with selection, refresh, citation and publish under the command gate. Recheck
stale candidates in bounded batches; protect in-flight reads and use restrictive
tenant-qualified references. Reserve capacity for closure and snapshots; refuse
quota overflow without evicting protected data. Verify rights before acquisition,
retention and redistribution, including backups and offline demos. Public does
not mean redistributable. Restore consistent rights, pins, bytes and publications;
verify closure and digests and reauthorize before serving.

### Trestle boundary and acquisition safety

- Acquisition delivers bounded paths and bytes, not domain entities. Keep OSCAL
  discovery, parsing, version dispatch, validation, reference interpretation and
  Trestle calls in `packages/oscal` (ADRs 0002, 0012). Prefer the locked Compliance
  Trestle Python library directly, plus official version-specific NIST schemas
  and independent application checks. Never reserialize originals or snapshots.
  Report support per model/version; no implicit conversion or claim of exhaustive
  semantic validation. Do not execute Trestle projects, assemble Markdown or
  implement Profile Resolution (ADR 0016).
- Prefer generated `trestle.oscal.*.Model.model_validate` on safely parsed
  completed documents, including standalone files. Use compatible alias
  serialization for authored output only. Keep schema-only version paths.
  `Repository` and `is_valid_project_root` can identify candidate workspaces in
  confined staging; `.trestle`, listings and successful reads prove neither
  validity nor completeness. Check file, root, model and closure independently.
- `ManagedOSCAL.read` can trigger distributed loading and validation; warnings
  can still return a model. `ModelUtils.load_distributed` may omit missing
  fragments; a shell alone may validate. Exclude suspected split, mixed or
  incomplete models from reliance. Reuse safe helpers with explicit absolute
  roots only. No process CWD changes, ambient paths, caches, network, CLI model
  processing or fallback through `FetcherFactory` (local and remote transports).
  Skip helpers whose effects cannot be confined.
- Resolve references only against a bounded virtual tree at the pin. Resolve
  relative paths from the containing document and fragments against the right
  document. Support `trestle://` only through a tested workspace-root binding
  (include the first component after `://` in the workspace-relative path);
  it is not a network scheme.
  Reject ambiguous roots, escaping or encoded traversal, path aliases, unsafe
  schemes, missing targets and cyclic import chains with diagnostics. An explicit
  cross-source binding must name an independently authorized immutable occurrence;
  otherwise leave it unresolved. Never follow arbitrary URLs or fall back to HEAD.
- Restrict outbound Git access by server-side origin and repository allowlist,
  verified TLS and public destination checks at connection time, including DNS
  changes. Deny redirects, local/private/metadata destinations, embedded credentials,
  implicit credentials, alternate transports and repository-defined network access.
  Use isolated temporary staging for each fetch. The managed working copy
  must expose only permitted regular files from the pinned tree to the parser.
  Verify their bytes against that tree. Prohibit working-tree execution,
  hooks, filters, symlinks, submodule recursion and LFS retrieval. Treat displayed content as
  untrusted text and links as inert. Do not expose credentials or raw errors.
- Enforce limits on elapsed time, concurrency, transfer and expanded sizes, Git
  objects, files, document size, parser complexity, graph depth and fan-out, and
  tenant storage. Abort and clean up on limit or cancellation. Isolate individual
  document diagnostics; never expose a partially committed snapshot as complete.

### Source authorization and commands

Centralize decisions on trusted actor, tenant, action and source, including
indirect dependencies. The ADR 0029 §3 amendment defines the following separation of authority.
The Product Owner confirmed the initial assignment on 2026-12-27.

| Action | Required authority |
|---|---|
| Register; configure, deactivate or retire | Require `repository:manage` under server policy. No implicit fetch. |
| Acquire or refresh | Require `repository:sync` on an approved active source. This permission alone grants no configuration right. |
| Discover or read retained material | Active tenant `catalog:read` for approved public sources initially; no network side effects. |
| Onboard or extend external Catalog | Source read plus `catalog:import` via the [0031 path](0031-cross-source-context.md). |
| Author mappings | `catalog:write` plus access to all sides of the document being read or written. |
| Cite or publish | Source read plus applicable [native AR authority](0032-external-assessment-results.md). |

Carry source keys through search, counts, Catalog browsing, selectors, reverse
navigation, evidence, history, exports, downloads, diagnostics and combined views
including any Explorer integration. Filter before pagination or aggregation;
recheck before serving cached or derived data. Deny inseparable representations
when a required source is forbidden; never redact an original and call it intact.
For a [multi-pair collection](0031-cross-source-context.md), check the full
protected source set, not just the selected pair. Include indirect consumers
(Profile/baseline selectors, import replay, previews and download links); deny
unsupported uses rather than losing the source key. Preservation is independent
of current access. No speculative ACL schema, policy engine or admin console.

**Initial grants (12).** Under the [ADR 0029 amendment](0029-alpha-authorization-types-provenance.md),
only an active `TENANT_ADMIN` in the relevant tenant receives both permissions.
Enforce the explicitly reviewed allowlist. Check the requested permission
independently of role names, library permissions and other grants. Never
trigger a test fetch from administration or refresh while reading local data.
The existing demo Catalog editor receives neither permission.

- Apply ADRs 0003, 0005–0007 and 0029 §§3, 8, 10. Require trusted active membership,
  explicit acquisition authority before network I/O,
  and authorized reads for discovery, cached bytes, diagnostics and exports.
  Public origin confers no tenant access. Scope storage, keys, joins and caches
  by tenant; enforce composite references and least-privilege runtime grants.
  No implied fetch right from browsing or a System role. Perform external I/O and
  input checks **outside** the installation gate. Inside the bounded command,
  recheck actor, grants, registration version, view generation, scope, quotas and staged digests;
  commit the application-visible binding atomically or discard the candidate.
  Make the verified inputs durable before exposing their binding. Never
  assume one transaction spans Git and PostgreSQL. A retry reuses the same pin.

## Alternatives, consequences and migration

Live links cannot preserve a disappearing source. A complete mirror can retain
unrelated history, while copying every external document into Governance Git
obscures ownership. Use bounded local workspaces for inspection and selectively
protect the exact bytes, manifests and [historical contexts](0031-cross-source-context.md)
required for replay.

The earlier proposal preferred PostgreSQL for retained bytes. The target
retention medium remains open under ADR 0033. Existing protected copies remain
subject to their current storage and deletion safeguards until an approved
transition verifies recovery. Do not backfill origins for old imports.

Back up and restore protected inputs, dependencies and decisions consistently.
Preserve the [ADR 0032](0032-external-assessment-results.md) restore-without-Git
obligation pending an explicit scope decision. Access to a working copy or
upstream alone cannot demonstrate that guarantee. A digest detects change
but cannot authenticate the publisher.

## Acceptance criteria

These criteria cover the full external-source design. They do not define a
work package or add requirements to 29.1c4a or 29.1c4b.

### Catalog acquisition and isolation

- Use two approved Technical Repositories containing the same Catalog.
  Verify distinct source IDs, commit and path bindings, unchanged original
  bytes and no writes to either upstream. Refresh one repository while
  reading the other. Verify that a failed refresh exposes no mixed state.
- Submit a commit with one valid and one invalid supported Catalog. Activate
  neither. Check the initial failure and a failure after successful activation.
  A valid Catalog set accompanied by an unrelated AR passes this Catalog check.
- Start two refreshes at generation 17. Activate one as generation 18. Reject
  the late candidate even if its commit still validates. Verify that generation
  18, its complete Catalog set and all explicit business selections survive.
- Verify that ordinary local reads and source administration initiate no
  network calls. Disable external acquisition and continue to read already
  authorized, available local material.
- Exercise identical IDs across tenants and repositories, revoked permission
  during fetch, malformed files, unsafe paths and destinations, resource
  exhaustion and interrupted refresh. Verify rollback and isolation.
- Compare standalone and nested workspace fixtures. Reject partial loads and
  prove no parser-triggered network access, filesystem escape or mutation.

### Wider integration and historical replay

Preferred January 2027 candidate, pending final access, closure and rights
verification: [cncf-compliance](https://github.com/oscal-compass-lab/cncf-compliance)
at `17e8db19ccc7a1319433055eae2e3f274e6c399b` then
`4eaf57734e321dc06f1ca28d7b3e7c390dc676f7`. Equal individual files at other
commits do not establish the same context. These are not runtime defaults.

- From the authenticated GUI fetch a real approved repository, discover
  completed files, repeat a pin and refresh after ref movement. Verify byte
  identity, provenance and no upstream writes. Verify offline operation
  with external acquisition disabled.

- Remove network access and upstream availability. Restore retained manifests
  and bytes, verify digests, reproduce the same closure and diagnostics, and
  reject corrupted copies without live substitution.
- Exercise expiry, overlapping selections, working and historical references,
  force-push, replacement, shared bytes and cleanup races. Test isolated manage-only and
  sync-only permission inputs, revoked cache access and quota refusal.

## Product Owner decisions and deferrals

A presenter who initiates a live refresh needs an active `TENANT_ADMIN` membership. Confirm allowed origins, roots, the model/version matrix,
retention rights, quotas and offline distribution
before the corresponding operations. Refuse reliance where preservation is
prohibited. For Technical Repositories, exclude private credentials, upstream
writes, pull requests, branch management, orchestration, scheduled synchronization,
Markdown assembly, general distributed reconstruction and Profile Resolution.
Defer source-specific ACLs.
