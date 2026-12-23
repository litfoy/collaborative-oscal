# System architecture

## System overview

The initial system is a self-hostable modular monolith with a Next.js/React/TypeScript browser application, a Python/FastAPI/Pydantic API, and PostgreSQL. The API exposes public health, protected identity and tenant endpoints, read-only tenant-scoped Catalog Explorer endpoints, basic tenant-scoped Profile authoring, and a control implementation register. It does not connect to the database during health checks or startup. A future worker belongs in the same deployment boundary until workload and operational evidence justify separation.

Catalog import is available through the browser, API and CLI. User-facing workflows include Control Mappings, Systems, SSPs, Assessment Plans and Assessment Results. Catalog editing, general Profile resolution, managed evidence storage, dedicated risk and POA&M workflows, continuous compliance orchestration and external Git integration remain deferred. See [ADR 0009](../adr/0009-revision-safe-control-implementations.md).

## Module boundaries

| Boundary | Ownership and responsibility | Current state |
|---|---|---|
| `apps/web` | User interface and browser-side API client | Authenticated browser application with a Next.js Backend-for-Frontend |
| `apps/api/app` | HTTP routing, OIDC token verification, configuration, application services, and persistence wiring | Public health, protected identity and tenant endpoints, and tenant-scoped GRC workflows |
| `apps/api/app/domain` | Tenant, organization, catalog/revision, and Profile entities and domain invariants | Initial entities and repository interfaces |
| `apps/api/app/persistence` | PostgreSQL mappings, transactions, and tenant-scoped repositories | SQLAlchemy and Alembic foundation |
| `packages/domain` | Future cross-application domain package boundary | No separately packaged domain library |
| `packages/oscal` | OSCAL digest, catalog projections, safe JSON/YAML parser, versioned validation, and compatible Trestle-backed authoring | Catalog import and authoring/validation for Profiles, Mapping collections, Component Definitions, and SSPs |
| `packages/collaboration` | Collaboration concepts and application services | Planned boundary; not scaffolded yet |
| `packages/automation` | Future scheduled/event-triggered jobs and policy automation | Planned boundary; not scaffolded yet |
| `packages/authorization` | Future separately packaged authorization boundary | Documentation only; current implementation is in `apps/api/app` |
| `apps/worker` | Future background execution entry point | Planned boundary; not scaffolded yet |

These are logical boundaries, not separate services. Cross-module dependencies should flow through explicit application interfaces rather than importing another module's internal implementation.

## Data ownership and persistence

Business modules should own their entities, invariants, and repository interfaces. The API layer owns HTTP schemas and maps those schemas to application-level inputs/outputs; persistence models must not become public API or domain models. PostgreSQL is the planned transactional system of record. JSONB is appropriate for versioned OSCAL artifact documents and schema-dependent content, while relational columns should own identifiers, tenant associations, lifecycle metadata, and query-critical relationships. Object storage using an S3-compatible interface is deferred until evidence files are in scope.

Schema and migrations exist for the initial domain records. Database credentials remain deployment configuration; no deployment secrets are committed. The health endpoint remains independent from database availability.

## OSCAL and compliance-trestle

OSCAL is the interoperability format, not the domain model. The OSCAL boundary owns deterministic digests, group/control index projections, safe JSON/YAML parsing, versioned validation, and Trestle-backed authoring/serialization where version-compatible. Newly authored compatible Profiles, Mapping collections, Component Definitions, and SSPs default to 1.2.1 and their final serialized output is independently checked against the official version-specific NIST schema. Supported legacy/newer compatibility paths remain, and imported Catalogs and immutable historical documents are not reserialized. Component Definitions and SSPs use 1.2.3 when required component types are not representable in 1.2.1. Profile authoring retains ordered, identity-stable imports referencing exact Catalog revisions; it does not resolve or copy the Catalogs. See [ADR 0011](../adr/0011-multiple-profile-catalog-imports.md) and [ADR 0012](../adr/0012-oscal-versioned-schemas.md) for the version policy and limitations. Validation does not claim exhaustive NIST Metaschema semantic validation; see [Catalog import](../catalog-import.md). Domain services own application concepts and delegate OSCAL representations to the `packages/oscal` boundary.

## Tenant isolation

Tenant identity must be derived from a verified OIDC access token and an active database membership, then passed explicitly through application and repository calls. Every tenant-owned read/write scopes by tenant; authorization must be checked at the service/data boundary, not just in the UI or route. Composite foreign keys enforce same-tenant associations in the initial shared-schema model. The reusable tenant dependency constructs an authorized context from the selected tenant and a current membership lookup; it does not trust a tenant header or token claim. PostgreSQL row-level security remains a possible defense-in-depth layer, but is not enabled without a tested policy lifecycle.

## Authentication and authorization

OIDC access-token verification, provider-neutral application identities, database-backed tenant memberships, tenant-scoped RBAC, and reusable FastAPI dependencies are implemented. Keycloak is the optional local reference provider; no Keycloak dependency appears in domain or application code. The identity endpoint `/api/v1/me` does not require tenant membership; Catalog reads require `catalog:read`, Catalog imports require `catalog:import` and Profile writes require `catalog:write`. See [Identity and access](identity-and-access.md) for the token profile, configuration, authorization boundary, local provider setup, bootstrap operation, and limitations. Production deployments still need operational secrets, TLS, log retention, and provider-specific profile review.

## Local development

Follow the root [README](../../README.md): copy `.env.example`, start PostgreSQL with Compose, apply migrations from `apps/api`, run the API, and run the web workspace from the repository root. The optional local Keycloak service and development access-token flow are documented in [Identity and access](identity-and-access.md). Unit tests do not need a database; PostgreSQL integration tests require a dedicated database ending in `_test`. CI runs these integration tests against a PostgreSQL service.

## Security and operations

Secrets belong in local ignored environment files or a deployment secret manager. Compose binds PostgreSQL and optional development Keycloak to loopback. Production requires externally managed secrets, TLS and deployment-specific network controls, backups, audit-log retention, monitoring, and provider-specific access-token profile configuration; this repository does not provide production deployment hardening.

## Publisher independence and source fidelity

Collaborative OSCAL treats OSCAL as its native information model and interoperability standard.

The application MUST support conformant OSCAL documents within its declared model, version and functional support scope, independently of their publisher.

Missing optional OSCAL elements MUST NOT prevent otherwise supported document processing.

Publisher-specific conventions, proprietary extensions and locally enriched metadata MUST NOT become implicit prerequisites for standard OSCAL functionality.

Imported source documents MUST preserve their original OSCAL content, document identity and declared metadata.

Application-specific metadata and derived projections MUST remain distinguishable from authoritative source content.

Any intentional creation of an enriched or modified document must preserve traceability to its source and follow the applicable OSCAL document identity and versioning requirements.

These principles apply equally to externally imported documents, bundled examples, demonstration data and automated import workflows.

Related architectural decisions:

- [ADR 0002 – OSCAL adapter boundary](../adr/0002-oscal-adapter-boundary.md)
- [ADR 0004 – OSCAL revision snapshots](../adr/0004-relational-metadata-and-oscal-jsonb.md)
- [ADR 0012 – Version-specific OSCAL validation](../adr/0012-oscal-versioned-schemas.md)

## Open architectural decisions

- When should the initial shared-schema tenant model be supplemented by stronger
  partitioning or PostgreSQL row-level security?
- Which OSCAL versions and artifact types are first-class, and which Trestle operations should be wrapped?
- What audit event schema, retention, and tamper-resistance requirements apply?
- When should evidence storage be introduced, and which S3-compatible API/features are required?
- Which background job identity and permission lifecycle are required before introducing automation?
