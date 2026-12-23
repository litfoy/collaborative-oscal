# ADR 0030: External OSCAL sources and read-only Git integration

- **Status:** Proposed
- **Date:** 2026-12-22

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

Add an optional acquisition adapter inside the modular monolith (ADRs 0001,
0004). Start with explicitly requested, anonymous, read-only Git fetches from
approved public HTTPS repositories. No Git server, checkout or network access
is required for ordinary operation. Never store application operational data in
Git. PostgreSQL remains authoritative for registrations, retained copies,
relationships and decisions; the publisher alone owns the external originals.
Do not change repositories, require a manifest from publishers or install hooks.

Initial scope: authenticated application-initiated acquisition and refresh of
explicitly approved public HTTPS Git repositories. Process completed, supported
OSCAL **JSON** in supported Trestle workspaces or standalone. Interpret controlled
`trestle://` references only in a proven workspace. Include generic external AR
inspection and the versioned [Compass Lab reading](0032-external-assessment-results.md).
This does not narrow ordinary standalone Catalog import. A separately selected
report may be retained as inert supporting evidence, not executed or assembled.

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

### Selection and retention

Fetch scope bounds inspection, not retention. Combine all obligations; a single
mutable status or last access time cannot represent them.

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
  Use isolated temporary storage, no working-tree execution, hooks, filters,
  symlinks, submodule recursion or LFS retrieval. Treat displayed content as
  untrusted text and links as inert. Do not expose credentials or raw errors.
- Enforce limits on elapsed time, concurrency, transfer and expanded sizes, Git
  objects, files, document size, parser complexity, graph depth and fan-out, and
  tenant storage. Abort and clean up on limit or cancellation. Isolate individual
  document diagnostics; never expose a partially committed snapshot as complete.

### Source authorization and commands

Centralize decisions on trusted actor, tenant, action and source, including
indirect dependencies. Proposed extension of ADR 0029 §3, not existing grants:

| Action | Required authority |
|---|---|
| Register; configure, deactivate or retire | Explicit source administration under server policy; no implicit fetch. |
| Acquire or refresh | Independently assignable acquisition authority on an approved active source; no configuration right. |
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

**Grant review before implementation (12).** `ROLE_PERMISSIONS` currently gives
`TENANT_ADMIN` `frozenset(Permission)`. Merely extending that enum would expand
authority. Require a human-reviewed explicit allowlist of assignments and negative
tests for every existing role, including demo, CLI and seed paths. Neither admin,
import, read nor write alone implies network access. Administration must not
trigger a test fetch; discovery of retained data must not refresh implicitly.
See the proposed [ADR 0029 amendment](0029-alpha-authorization-types-provenance.md).

- Apply ADRs 0003, 0005–0007 and 0029 §§3, 8, 10. Require trusted active membership,
  explicit acquisition authority before network I/O,
  and authorized reads for discovery, cached bytes, diagnostics and exports.
  Public origin confers no tenant access. Scope storage, keys, joins and caches
  by tenant; enforce composite references and least-privilege runtime grants.
  No implied fetch right from browsing or a System role. Perform external I/O and
  input checks **outside** the installation gate. Inside the bounded command,
  recheck actor, grants, registration version, scope, quotas and staged digests;
  commit atomically or discard. A retry reuses the same pin, not a moving ref.

## Alternatives, consequences and migration

Live links lose history; mirroring operational data in Git introduces a second
writer and deployment dependency. A full repository mirror retains unrelated
content. Prefer additive source, occurrence, byte and manifest storage in
PostgreSQL with immutable referenced rows and deletion protection. Back up and
restore bytes with manifests and [historical contexts](./0031-cross-source-context.md).
This costs storage and may limit large repositories. Do not backfill origins for
old imports or require a connector at startup. A digest detects change, not
publisher authenticity. No new service, worker or dependency is selected here.

## Acceptance criteria

Preferred January 2027 candidate, pending final access, closure and rights
verification: [cncf-compliance](https://github.com/oscal-compass-lab/cncf-compliance)
at `17e8db19ccc7a1319433055eae2e3f274e6c399b` then
`4eaf57734e321dc06f1ca28d7b3e7c390dc676f7`. Equal individual files at other
commits do not establish the same context. These are not runtime defaults.

- Run standalone with Git disabled. From the authenticated GUI fetch a real
  approved repository, discover completed files, repeat a pin and refresh after
  ref movement. Verify byte identity, provenance and no upstream writes.
- Exercise identical IDs across tenants and repositories, revoked permission
  during fetch, malformed files, unsafe paths/network destinations, resource
  exhaustion and interrupted refresh. Demonstrate rollback and no leakage.
- Remove network access and upstream availability. Restore retained manifests
  and bytes, verify digests, reproduce the same closure and diagnostics, and
  reject corrupted copies without live substitution.
- Exercise expiry, overlapping selections, working and historical references,
  force-push, replacement, shared bytes and cleanup races. Test admin-only vs
  refresh-only, revoked cache access and quota refusal. Compare standalone and
  nested workspace fixtures; reject partial loads and prove no parser-triggered
  network access, filesystem escape or workspace mutation.

## Product Owner decisions and deferrals

Obtain explicit role assignments before implementation, including how the
authenticated presenter may refresh without granting every Catalog editor
network authority. A demo identity gets no exception. Confirm allowed origins,
roots, model/version matrix, retention rights, quotas and offline distribution
before the corresponding operations. Refuse reliance where preservation is
prohibited. Exclude private credentials, upstream writes, pull requests, branch
management, orchestration, scheduled synchronization, Markdown assembly, general
distributed reconstruction and Profile Resolution. Defer source-specific ACLs.
