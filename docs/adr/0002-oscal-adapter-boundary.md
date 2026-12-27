# ADR 0002: Isolate OSCAL and Trestle behind an adapter boundary

- **Status:** Accepted
- **Date:** 2026-11-09

## Context

OSCAL documents are interoperability artifacts whose structure and versions may evolve. IBM compliance-trestle is a useful open-source integration candidate, but it must not dictate domain modeling or become a required hosted dependency.

## Decision

Place OSCAL parsing, validation, canonical JSON representation, import/export, and any Trestle calls behind `packages/oscal`. Keep domain/application models independent of OSCAL serialization structures. Use Trestle as an isolated adapter, not as the domain model.

## Consequences

The domain can evolve independently of OSCAL schemas and Trestle releases. The
package uses compliance-trestle 5.2.x generated models to validate selected Catalog
and Profile versions, but does not serialize source documents through them. Version-specific
support and bundled-schema selection are defined in
[ADR 0012](0012-oscal-versioned-schemas.md). The adapter does not expose Trestle
types outside `packages/oscal`; JSON Schema validation does not claim exhaustive
NIST Metaschema semantic coverage. Compatibility details and limitations are
maintained in the [Catalog import guide](../catalog-import.md).

## Proposed amendment — 2026-12-27 — Trestle-first processing

The accepted adapter boundary remains in force. This proposal clarifies how
[ADR 0034](0034-git-repository-architecture.md) uses it for repository operations.

### Responsibilities

Prefer Compliance Trestle for parsing, validation, construction, serialization
and workspace operations wherever verified support preserves the required
content and semantics for the declared OSCAL model and version.

- Keep every Trestle call and library-specific type inside `packages/oscal`.
  Expose application-owned inputs, results and diagnostics. The existing
  package provides the adapter boundary.
- The proposed `ValidatorService` coordinates validation through that adapter.
  It reports the document, declared version, checks performed, validator
  version, duration and outcome. Keep application integrity checks separate.
- Repository services select the authorized revision and coordinate access.
  Validate supported technical catalogs after fetch and before activation.
  Validate Governance documents on load before use and validate the final
  serialized candidate before saving. Keep Git transport, synchronization
  and persistence decisions outside the OSCAL adapter.

### Source fidelity and compatibility

For imported catalogs, external originals and historical snapshots, validate
without rewriting the source. Preserve original bytes where available, including
content omitted from a validation view. For compatible application-authored
documents, use generated Trestle models for construction and serialization.
Independently validate the final JSON against the official version-specific
NIST schema. Reject silent loss or coercion of explicitly authored content.

Retain [ADR 0012](0012-oscal-versioned-schemas.md)'s model and version rules,
including bundled schema-only paths. Its reference to Trestle 5.2.0 records the
earlier baseline. The [Catalog import guide](../catalog-import.md) documents
5.2.1 for the current project. A dependency update alone does not expand the
supported OSCAL versions or change the validation path.

Loading a model does not establish fragment completeness, schema validity,
reference resolution or governance approval. Verify split-model assembly and
workspace-relative resolution for each supported layout before relying on them.
Report missing required fragments and unsupported layouts explicitly. An
application-resolved reference provides no evidence of native offline resolution.
This amendment leaves the deferral of Profile resolution in
[ADR 0016](0016-defer-profile-resolution.md) unchanged.
