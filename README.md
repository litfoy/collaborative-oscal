# Collaborative OSCAL

**Connecting Compliance as Code with human assessment**

[Deutsch](README.de.md) · [Local demo](#local-demo) · [Architecture](docs/architecture/overview.md) · [Contributing](CONTRIBUTING.md) · [Roadmap](#roadmap-and-beta-criteria)

Collaborative OSCAL is a self-hosted, open-source application for security, privacy, audit and governance teams. Teams assess the same published system description in a browser. Each team defines its own objectives and records its own findings. When the system changes, reviewers can still see which version they assessed.

The application uses [Compliance Trestle](https://github.com/oscal-compass/compliance-trestle) to validate [OSCAL documents](https://pages.nist.gov/OSCAL/). Reviewers do not need to use Git or edit JSON.

> **Alpha · Use fictional data only.** The project has not undergone an independent security audit. It is unsuitable for production, confidential data or authoritative compliance decisions. Teams can record separate findings today. Verification of individual assessor independence is still under development.

## What does a passing check prove?

In [OSCAL Compass Lab’s cncf-compliance repository](https://github.com/oscal-compass-lab/cncf-compliance), Privateer reported a passing check for Jaeger. It found a file named `GOVERNANCE.md`. A reviewer assessing least privilege still has a question. **Who actually has administrative access?**

![Proposed Jaeger workflow. Reviewers link the Privateer result to a local requirement. Each finding retains the source revisions, mapping and rationale.](./assets/collaborative-oscal-sources.svg)

**Our goal** is to let engineering teams keep their existing Trestle workflows. Reviewers should be able to link finished OSCAL documents from multiple sources to their own requirements and preserve the versions and mappings behind each decision.

**Today**, we have [examined the Jaeger data outside the application](#how-this-fits-with-oscal-compass). The mapping illustrates a possible interpretation by a reviewer. Direct read-only Git access is planned for the showcase.

## One safeguard, three questions

Even without external sources, teams can examine the same published System Security Plan (SSP) from different perspectives. In this example, an automated check confirms that all administrators must use multi-factor authentication (MFA) at sign-in. Which other actions require a second factor?

![Three teams assess the same documented multi-factor authentication setup.](./assets/collaborative-oscal-vision.svg)

- **Information security** — Do all administrative accounts require MFA?
- **Data protection** — Can anyone export personal data without a second factor?
- **AI governance** — Must reviewers reauthenticate before approving a model release?

The sign-in check answers the first question. The other two require evidence about exports and release approvals. Each team defines its objectives in an Assessment Plan (AP) and records observations and findings in Assessment Results (AR).

## Local demo

Run the following command from the repository root with Docker Compose v2 or later. Startup applies database migrations and loads fictional demo data. Back up any existing demo database before upgrading.

```bash
docker compose up --build -d
```

Open [http://localhost:3000](http://localhost:3000). The local demo uses one shared identity and requires no external identity provider. **Keep it private.** Anyone with access has the same privileges.

### Try the AI governance scenario

1. Open **Agentic AI Development Platform** in the Acme workspace. Look for the published SSP and the components used by this fictional development platform.
2. Follow the assessment plan to the objective for model version traceability.
3. Read the observation for `MG-2.2-006`. Only two of three sampled releases could be traced to an exact approved model version in the registry. The finding `not-satisfied` applies to this objective alone.

The demo includes NIST SP 800-53, a catalog based on the [NIST AI RMF Generative AI Profile](https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-generative-artificial-intelligence) and EU AI Act content. Example mappings show relationships between controls. They establish neither legal equivalence nor regulatory compliance. The evidence links are fictional.

Fresh demos import the unmodified [NIST GenAI](examples/catalogs/nist-ai-rmf-gen-ai-1.0.0-catalog.provenance.json) and [EU AI Act](examples/catalogs/eu_ai_act_catalog.provenance.json) OSCAL catalogs. Completed demos retain their historical revisions. EU catalog summaries are not authoritative legal text.

[Demo setup and troubleshooting](docs/architecture/ai-governance-demo-seed.md) · [Development guide](docs/development.md)

## What works today

| Area | Implemented capability or status |
| --- | --- |
| Catalogs | Import, hierarchical browsing and immutable source revisions. |
| Profiles | Explicit control selection from multiple pinned catalog revisions. Full OSCAL Profile Resolution is deferred. |
| Control mappings | Explicit cross-catalog relationships, without automatic equivalence or compliance inference. |
| Component definitions | Reusable safeguards represented through OSCAL Component Definitions. |
| Systems and implementation register | Information systems, concrete system components and requirement-specific implementation records. |
| Compliance Explorer | **Read-only** Requirements and Measures views for a selected system and one to five Profiles. Shared source controls are deduplicated with Profile memberships retained. Only implementations explicitly linked to the selected system are displayed. |
| System Security Plans (SSPs) | Catalog-based plans, validation, explicit implementation membership and immutable published document versions. |
| Assessment Plans (APs) | Scope, objectives, subjects, activities, tasks, roles and references to historical SSP versions. |
| Assessment Results (ARs) | Human-authored or imported assessed controls, observations, evidence references and findings linked to historical AP versions. |
| Assessment automation | Authenticated, tenant-scoped REST import of supported native OSCAL 1.2.1 Assessment Results JSON into the existing working/publication lifecycle. |
| Publication and history | Mutable working records with immutable published SSP/AP/AR snapshots and pinned historical references. |
| Optimistic concurrency | Aggregate-level protection is implemented for APs, ARs, SSPs, Profiles, Mapping Collections, Component Definitions, Information Systems, individual System Components and Control Implementations (including Responsibilities). The maintainer has reviewed and verified APs, ARs and SSPs with AI assistance, not as an external audit. Review of Profiles and Mapping Collections is pending. |
| Supply-chain visibility | CycloneDX dependency SBOM generation for Python/API and npm/web runtime and development dependencies, configured in CI. |
| Shared evidence management | Managed, versioned evidence storage and reuse across assessments: **not implemented**. |
| Risk and POA&M management | Dedicated risk treatment and remediation workflows: **not implemented**. |

Native OSCAL Assessment Results import uses the same working-state validation, pinned AP context and publication lifecycle as human-authored results. Evidence is currently represented by OSCAL references, not managed evidence files. See the [Assessment Results REST Import guide](docs/assessment-result-import.md).

The interface supports English and German. Changing the language leaves imported and user-authored content unchanged.

### Explore a system

Create or select **one to five Profiles** and choose a system in the read-only Compliance Explorer. The default demo does not create these Profiles. Selecting them here creates no permanent assignment and says nothing about applicability.

**Requirements** retains Profile membership when the same source control appears more than once. **Measures** groups only the current page. An empty implementation entry means that no linked implementation is documented for this system. The Explorer does not infer a failure, display assessment conclusions or calculate a compliance score.

### Authorization and participation history

[ADR 0029](docs/adr/0029-alpha-authorization-types-provenance.md) defines how the application will determine who contributed to the work being assessed and who may make an independent assessment.

- **Implemented foundations** include [separate database roles](docs/architecture/database-roles.md), [transaction boundaries](docs/architecture/command-transactions.md) and [tenant-scoped references](docs/architecture/relational-integrity.md). Implementations start unbound. The first system binding is permanent, even when an implementation is removed from an SSP.
- **Operational responsibilities** retain [stable assignment identities](docs/architecture/responsibility-assignments.md) and a record of removals. Personal assignments start pending, including self-assignments. These records stay in the application and are excluded from OSCAL exports.
- **Participation history** is at the [journal schema stage](docs/architecture/participation-journal.md) (29.1c4a). The application does not yet record participation events. Systems that predate activation have a gap in their history. **Missing history cannot demonstrate independence.**

The next step within ADR 0029 (29.1c4b) is to write events and allocate their order in one transaction, including concurrent changes to SSP membership and rollbacks. Mandatory capture, resource permissions, confirmation of assignments, assessment types, personal separation of duties and a multi-user demo follow in later packages.

## Architecture

Collaborative OSCAL is a modular monolith. The Next.js, React and TypeScript frontend uses a backend for frontend (BFF). The Python API uses FastAPI, SQLAlchemy and PostgreSQL. [OpenID Connect and tenant membership](docs/architecture/identity-and-access.md) underpin access outside the local demo.

A published AP references a specific published SSP version. Published results reference a specific AP version. Editing a working document leaves this history intact. New documents generally use OSCAL 1.2.1. Imported and historical documents retain their declared versions.

### How this fits with OSCAL Compass

Python lets the project reuse [Compliance Trestle](https://github.com/oscal-compass/compliance-trestle) through an [adapter](docs/adr/0002-oscal-adapter-boundary.md). Validation combines Trestle models, applicable NIST JSON Schemas and application-level integrity checks. Semantic validation remains incomplete.

**Today**, the demo uses an unmodified GenAI catalog from [OSCAL Compass](https://oscal-compass.dev/). Teams can link requirements across catalog revisions with [control mappings](docs/control-mappings.md). A mapping describes a relationship. Reviewers decide whether the evidence supports their objective. The REST import requires exactly one result entry and a reference to the selected AP version. It creates a draft.

**What we tested outside the application.** We compared published OSCAL documents for Jaeger across two revisions of [OSCAL Compass Lab · cncf-compliance](https://github.com/oscal-compass-lab/cncf-compliance). For control `CNSC-188`, Privateer reported a pass with medium confidence. The check found `GOVERNANCE.md`. Who actually holds which access rights remains an open question.

**What we plan to demonstrate.** A reviewer links the technical control to a local least privilege requirement. She can see what the check establishes and record what evidence she still needs. After a refresh, she should still be able to retrieve the original mapping and the documents she relied on.

The external Assessment Results we examined do not meet the existing REST import requirements. We plan to show them in a separate read-only view. Direct Git and [Compliance to Policy](https://github.com/oscal-compass/compliance-to-policy) integrations are not available today.

See the [architecture overview](docs/architecture/overview.md), [domain model](docs/architecture/domain-model.md), [Architecture Decision Records](docs/adr/README.md), [aggregate concurrency ADR](docs/adr/0022-aggregate-optimistic-concurrency.md), [SSP ADR](docs/adr/0017-system-security-plans.md), [AP ADR](docs/adr/0019-assessment-plans.md) and [AR ADR](docs/adr/0020-assessment-results.md).

Schema-valid OSCAL documents do not by themselves establish regulatory compliance or guarantee interoperability with every OSCAL tool. See the [catalog import guide](docs/catalog-import.md), [Profile Resolution decision](docs/adr/0016-defer-profile-resolution.md) and [AI Governance interoperability findings](docs/architecture/ai-governance-demo-interoperability-findings-2026-11-17.md).

## Roadmap and beta criteria

These priorities describe the intended sequence. The dates are planning targets, not release commitments.

1. **December 2026 · Participation history.** Complete the review of the participation journal schema (29.1c4a) and decide on acceptance.
2. **January 2027 · Showcase for the OSCAL Compass community.** Trigger a live refresh from a public Git repository in the browser, read finished OSCAL documents and link the Jaeger example to a local requirement. Reviewers should be able to compare two pinned revisions even when the refresh finds no new changes. The source repository stays untouched.
3. **After the showcase · Resume ADR 0029.** Record participation events and their order in one transaction (29.1c4b). Git metadata alone cannot establish personal participation or independence.

**Longer term**, teams should be able to connect several external sources to their own OSCAL documents. Source teams retain authority over their documents. Reviewers own their mappings and judgments in Collaborative OSCAL. Standalone use without Git will remain available.

Additional priorities under consideration include a system inventory using OSCAL Inventory Items, risk treatment and remediation tracking through Plans of Action and Milestones (POA&M). Other candidates include versioned evidence reuse, cross-page Explorer views, shared parties and roles, catalog authoring, Profile Resolution and richer semantic checks. Scope and timing remain open.

Before a beta release, the project requires both of the following.

1. A documented consolidation and refactoring pass covering scope, findings and decisions.
2. Independent human review by an experienced Python and security reviewer other than the maintainer, with findings and responses published.

## Development and contributions

Development is **human-led and substantially AI-assisted**. The creator and maintainer brings experience in Java and C backend development, architecture and governance, with less hands-on experience in Python. The maintainer owns product direction, architectural decisions, acceptance and releases. AI tools assist with specifications, implementation and review. Some generated code still awaits independent manual review.

**Do you use Trestle or another OSCAL tool?** We would like to hear about a case where a reviewer still has to match a technical result to a governance requirement by hand. Which files do you need, and how do you identify the system version that was tested?

We especially welcome Python and security reviews, reproducible OSCAL interoperability cases and feedback from practitioners working across governance domains. Use fictional or sanitized examples. Sign off each commit with `git commit -s`.

CI runs API checks and PostgreSQL integration tests with separate database roles on pushes and pull requests. See the [development guide](docs/development.md) for backend and frontend checks and the [Assessment Results compatibility notes](docs/architecture/assessment-results-compatibility-probes-2026-11-17.md) for interoperability examples.

See [CONTRIBUTING.md](CONTRIBUTING.md) for contribution requirements, [MAINTAINERS.md](MAINTAINERS.md) for maintainer responsibilities and [SECURITY.md](SECURITY.md) for responsible vulnerability reporting. Project use of AI and contributor expectations are documented in [AI_USAGE.md](AI_USAGE.md).

## Acknowledgements

Collaborative OSCAL builds on the work of many open-source projects and communities:

- [NIST OSCAL](https://pages.nist.gov/OSCAL/) — the underlying open standard.
- [OSCAL Compass](https://github.com/oscal-compass) — tools and resources for OSCAL-based compliance workflows.
- [Compliance Trestle](https://github.com/oscal-compass/compliance-trestle) — OSCAL document processing and validation.
- [OSCAL Compass Content](https://github.com/oscal-compass/oscal-content) — reusable content, including the NIST AI RMF Generative AI catalog used in the demo.
- The maintainers, contributors and other open-source libraries that make this project possible.
- Exchanges of ideas in the LF AI & Data Security & Compliance Working Group.

Collaborative OSCAL is independent and is **not officially affiliated with or endorsed by** NIST, OSCAL Compass, CNCF or the Linux Foundation.

## License

The project's own software is licensed under the [Apache License 2.0](LICENSE), with project attribution notices in [NOTICE](NOTICE).

Third-party catalogs, schemas, fixtures, dependencies and container contents retain their respective licenses and attribution obligations. The software license does **not** relicense third-party material. See:

- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- [docs/license-compliance-assessment.md](docs/license-compliance-assessment.md)
- [docs/npm-license-inventory.json](docs/npm-license-inventory.json)
- [docs/python-license-inventory.runtime.json](docs/python-license-inventory.runtime.json)

To the extent that copyright or similar rights are held by the Collaborative OSCAL contributors, project-authored documentation is made available under [Creative Commons Attribution 4.0 International](LICENSES/CC-BY-4.0.txt) (CC BY 4.0). This scope includes the root files `README.md`, `README.de.md`, `CONTRIBUTING.md`, `SECURITY.md`, `MAINTAINERS.md`, `AI_USAGE.md`, and `TECHNICAL_DEBT.md`; `assets/README.md`; and project-authored Markdown under `docs/`, including Architecture Decision Records and architecture documentation. It applies to authored material, not third-party content embedded in those documents.

The project-authored graphical documentation and the status of each image are described separately in [assets/README.md](assets/README.md). `CODE_OF_CONDUCT.md` is adapted from the Contributor Covenant, version 2.1, and remains subject to that version's upstream CC BY 4.0 terms as documented in the file; it is not included in the project-authored documentation grant.

The scope excludes software source code and scripts (Apache-2.0); third-party documentation and copied normative material; OSCAL catalogs and schemas; test fixtures; provenance manifests; generated dependency inventories and SBOMs; third-party graphical assets; license texts and third-party notices; and files carrying their own applicable licensing terms. Those materials retain their own terms. Nothing here relicenses third-party material.

## Further reading

- [NIST OSCAL](https://pages.nist.gov/OSCAL/)
- [OSCAL Compass](https://oscal-compass.dev/) · [GitHub](https://github.com/oscal-compass)
- [Compliance Trestle documentation](https://oscal-compass.github.io/compliance-trestle/)
- [NIST AI Risk Management Framework](https://www.nist.gov/itl/ai-risk-management-framework)
- [LF AI & Data](https://lfaidata.foundation/)
- [BSI – Stand-der-Technik-Bibliothek](https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek)
