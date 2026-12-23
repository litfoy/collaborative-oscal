# Domain boundary

The first GRC domain entities and invariants live in `apps/api/app/domain`, with
application operations in `apps/api/app/application` and repository protocols in
`apps/api/app/domain/repositories.py`. This logical boundary remains independent of
FastAPI, SQLAlchemy, and OSCAL serialization models. The `packages/domain` directory
is documentation for a future separately packaged library, not an installed Python
package.

Current internal entities include Tenant, Organization, Catalog, and CatalogRevision,
with domain-level organization hierarchy validation. Persistence and query
projections are in separate API modules. Authenticated tenant-scoped REST endpoints
include Catalogs, Profiles, Control Mappings, Assessment Plans and Assessment Results.
Catalog editing, dedicated risk workflows and managed evidence storage are not implemented.
