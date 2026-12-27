# ADR 0034: Git Repository Architecture

- **Status:** Proposed
- **Date:** 2026-12-27
- **Decision owner:** Product Owner
- **Parent decision:** [ADR 0033 — Git-authoritative OSCAL Document Storage](0033-git-authoritative-oscal-document-storage.md)
- **Related ADRs:** 0001, 0002, 0003, 0005, 0006, 0012, 0029, 0030, 0031, 0032

## Context

Engineering teams maintain independent repositories using Trestle or other OSCAL tools.
Collaborative OSCAL needs to inspect their catalogs and maintain its own documents
without modifying team repositories. Both activities require local Git operations,
yet only the application-owned repository permits authoring.

The first use case is to connect two team repositories, synchronize their catalogs and
show where each catalog came from. A team may publish additional OSCAL models without
requiring Collaborative OSCAL to process all of them during catalog discovery.

## Proposed decision

Each tenant has one writable Governance Repository and may register multiple read-only
Technical Repositories. Each repository has its own local Git working copy and workspace.
The application mediates access through the existing modular monolith.

| Capability | Governance Repository | Technical Repository |
|---|---|---|
| Content owner | Collaborative OSCAL on behalf of the tenant | Engineering team or external publisher |
| Remote | Configurable, optional for standalone operation | Registered, authorized upstream |
| Local reads | Authorized application operations | Authorized reads of validated revisions |
| Local Git updates | Application-managed document revisions | Synchronization of publisher content only |
| Author, commit and push | Application only, push requires a configured remote | Prohibited |
| Unexpected upstream changes | Report divergence and preserve the local state | Validate as a candidate revision |

### Governance Repository

Collaborative OSCAL is initially the sole operational writer. Its workspace uses standard
OSCAL documents and a Trestle-compatible layout. An authorized user may inspect and edit
an independent copy with compatible tools. Automated reimport, pull requests and external
contributions to the managed workspace remain outside the initial design.

A regular Git remote can receive application-authored history. If the remote diverges,
the service reports the conflict and preserves both histories. It must never silently
merge external changes, overwrite the remote or force-push during normal operation.
The push trigger and response to temporary remote unavailability remain open.

A complete clone exposes reachable history. Only recipients authorized for that history
may receive it. A more limited recipient needs a filtered export that excludes unrelated
documents and prepared revisions. Native offline resolution of external dependencies
remains an open requirement.

### Technical Repositories

The team remains the sole publisher. Collaborative OSCAL may fetch and materialize an
upstream revision locally. It may never edit, commit or push team documents.

The service interface and Git adapter enforce this distinction. Local filesystem writes
for synchronization are permitted. Use read-only remote credentials where available.
Registration and refresh must follow the approved acquisition restrictions in ADR 0030.
Support for additional transports or private upstreams requires separate review.

## Workspace layout

The following tenant-local paths are illustrative. Confirm exact model directory names
and supported workspace layouts against the project's Trestle version before adoption.
The service preserves each team's upstream layout.

```text
tenants/tenant-42/
├── governance/
│   ├── .git/
│   ├── .trestle/
│   └── mapping-collections/engineering-alignment/mapping-collection.json
└── technical/
    ├── team-a/
    │   ├── .git/
    │   ├── .trestle/
    │   └── catalogs/cnsc/catalog.json
    └── team-b/
        ├── .git/
        ├── .trestle/
        └── catalogs/cnsc/catalog.json
```

The local Mapping Collection illustrates a future application-owned revision under
ADR 0033. Creating these workspaces does not migrate the existing mapping store.

Even if both teams publish identical catalog bytes, the service records two occurrences.
Each retains its tenant, stable repository identity, full commit, path, model, declared
versions, document UUID where present, byte length, original digest and required fragments.
A registered repository keeps its identity independently of its display name.

This allows a shared catalog view and shared mappings for verified identical content
while preserving each origin. A mismatch must remain visible to authorized users.
The comparison algorithm and mapping eligibility rules belong to a separate decision.

## Service boundaries

```mermaid
flowchart TD
    App["Application services"] --> Tech["TechnicalRepositoryService"]
    App --> Gov["GovernanceRepositoryService"]
    Tech -->|extends| Base["GitRepositoryService"]
    Gov -->|extends| Base
    Base --> Git["GitAdapter"]
    Base --> Validation["ValidatorService"]
    Gov -->|serialize| OSCAL["OSCAL adapter"]
    Validation --> OSCAL
    OSCAL --> Trestle["Compliance Trestle"]
    OSCAL --> Schema["Version-specific schemas"]
```

| Component | Responsibility |
|---|---|
| Abstract GitRepositoryService | Share repository initialization, revision inspection, document reads, validation coordination and diagnostics. |
| TechnicalRepositoryService | Register authorized sources, synchronize revisions, discover catalogs and report occurrences. Expose no authoring or push operations. |
| GovernanceRepositoryService | Manage the local workspace, coordinate authorized saves and deletions, commit revisions and synchronize with the configured remote. |
| GitAdapter | Isolate Git operations and enforce capabilities for the registered repository type. |
| ValidatorService | Coordinate document validation and structured diagnostics through the OSCAL adapter. |
| OSCAL adapter in `packages/oscal` | Encapsulate Trestle models, parsing, serialization and version-specific schema support in accordance with ADRs 0002 and 0012. |

Keep shared read operations in the base service. Authoring remains exclusive to the
Governance service. Browser clients receive no direct filesystem or Git access.

## Synchronization and visibility

The backend authorizes each synchronization request. An explicit action in the frontend
is one possible trigger. The trigger mechanism and any schedule remain undecided.

For a Technical Repository, the service fetches the selected upstream state, identifies
the exact commit and prepares a consistent candidate workspace. It discovers supported
catalogs and validates them before making the candidate visible.

```mermaid
flowchart TD
    A["Authorize refresh"] --> B["Fetch and pin candidate commit"]
    B --> C["Prepare workspace and discover catalogs"]
    C --> D{"Validation successful?"}
    D -->|Yes| E["Expose validated revision"]
    D -->|No| F["Report failure and retain last valid view"]
```

The proposed initial policy activates a repository revision as a unit. If validation
fails, readers keep the previous validated view with a visible refresh error. On the
first failed synchronization, no validated view exists. Readers must never see a mix
of partially updated files. The Product Owner still needs to confirm whether valid
catalogs may advance independently when another catalog fails.

A missing control can make an existing mapping unusable without invalidating the catalog.
Report such a mapping separately and preserve its original historical bindings.

## Validation and interoperability

Use Compliance Trestle through the OSCAL adapter wherever it reliably supports the model
and version. Preserve the existing independent schema checks and original source bytes.

- Validate supported technical catalogs after fetching and before activation.
- Validate a loaded Governance document before application use.
- Serialize authored content through the adapter where supported, then validate the exact
  candidate document before saving it.
- Record the repository, revision where available, path, model, validator version,
  duration, result and appropriate diagnostics without exposing credentials.

The project baseline is Compliance Trestle 5.2.1. Existing project code uses selected
generated models for validation and serialization. Reported experiments also showed
that a split-model shell could load despite a missing fragment. Treat incomplete or
unsupported layouts explicitly. Confirm split-model support before enabling it.

Loading, structural validation, reference resolution and governance approval are
separate operations. Native cross-workspace resolution has not been established.
A resolver that uses application bindings cannot establish native Trestle portability.

## Authorization and operational consequences

Repository registration, acquisition, document access and Governance writes require
the corresponding tenant-scoped permissions. A locally available file grants no access.
Confine reads to the authorized workspace and pinned revision. Apply source restrictions
to indirect dependencies and protect credentials and repository history.

Independent working copies simplify Trestle integration and repeatable testing. They
increase local storage use and require coordination between readers and refreshes.
This design revises the checkout assumption in ADR 0030 while preserving standalone
operation without live network access for previously available content.

A synchronized working copy is replaceable. Historical reliance requires separate
retention of the actual evidence under ADRs 0030–0032. A successful push does not
establish a complete backup or approve a publication.

## Open decisions and scope

Confirm the initial split-model policy, activation granularity, synchronization triggers
and level of independent workspace usability. Select the Git implementation and locking
mechanism during technical design.

This proposal establishes repository boundaries. It does not authorize implementation,
change production storage authority or define a roadmap work package. Cross-store
publication integrity and recovery remain governed by the constraints in ADR 0033.
