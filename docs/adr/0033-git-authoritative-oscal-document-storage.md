# ADR 0033: Git-authoritative OSCAL Document Storage

- **Status:** Proposed
- **Date:** 2026-12-27
- **Decision owner:** Product Owner
- **Approved direction:** Option F with incremental migration strategy B, 2026-12-24
- **Companion:** [ADR 0034 — Git Repository Architecture](0034-git-repository-architecture.md)

## Decision boundary

The Product Owner approved the target storage direction and incremental migration strategy.
This proposed record describes their scope and consequences. The detailed allocation below
remains subject to review. Implementation, migration order and cutover require separate decisions.

## Context

Collaborative OSCAL currently stores complete OSCAL documents alongside relational
application data in PostgreSQL. This supports transactional updates within one database.
Engineering teams also maintain OSCAL documents in independent Git repositories.

The strategic goal is a continuous Git revision history of the application's own OSCAL
documents that users can inspect with compatible OSCAL tools. Periodic Git exports would
provide selected snapshots while leaving the authoritative revision history in PostgreSQL.
The Product Owner chose continuous native history and accepted the additional work of
coordinating document storage with application transactions.

The application must remain usable by people without Git knowledge and support independent
operation without a mandatory external Git hosting service.

## Decision

Git becomes the authoritative content store for complete, persisted OSCAL document
revisions managed by Collaborative OSCAL. Each revision has exactly one authoritative
content source throughout its lifecycle, including migration.

PostgreSQL retains authority over application decisions, permissions and the binding
between an application-visible revision and its content. External publishers retain
authority over the documents they maintain.

### Proposed allocation

| Information | Authority in the target architecture |
|---|---|
| Complete, saved application-owned Catalogs, Profiles, Component Definitions and Mapping Collections | Governance Git |
| Published System Security Plans (SSPs), Assessment Plans (APs) and Assessment Results (ARs) | Governance Git for the exact published document content |
| SSP assembly and incomplete AP or AR working state | PostgreSQL pending model-specific save rules |
| Tenants, identities, roles, permissions, workflow and separation of duties | PostgreSQL |
| Logical document identity, revision bindings, business validity and publication events | PostgreSQL |
| Repository registration, source selection and evidence reliance decisions | PostgreSQL |
| External OSCAL originals | The respective publisher |

Search indexes and navigation projections may remain in PostgreSQL. A derived projection
can be rebuilt from its inputs. An assessor's selection or interpretation is a business
record and must survive independently of any rebuild.

Local replicas support access to external documents. A protected historical copy preserves
what a decision relied upon. Its retention mechanism remains open. Registering a source or
retaining its bytes does not transfer authorship to Collaborative OSCAL.

### Revision and publication integrity

A logical document keeps its application identity across file moves. Every visible revision
must resolve to the exact content selected for that revision, including required fragments.
A repository's current branch tip cannot substitute for a missing historical binding.

A Git commit records content history. Approval, publisher identity, effective time,
visibility and authorization come from the corresponding application records.
For example, saving a complete AP revision does not publish the plan. A historical
publication must return its original snapshot even after subsequent edits.

The application must preserve the distinction between a digest of original bytes and the
canonical document digest used by the publication protocol. Original bytes must be retained
where required. Historical data must never acquire invented digests, approvals or actors.

A failure between Git and PostgreSQL must leave no visible publication with missing
content. A retry must preserve the original publisher and produce exactly one effective
publication. Keep prepared or unbound revisions out of ordinary reads and visible history.
Reject any Governance push, clone or export that would disclose them, including through
reachable ancestors. Authorization of the destination alone is insufficient.
A separate consistency design must demonstrate these properties before a production authority change.

## Incremental migration

Introducing repository infrastructure leaves existing storage authority unchanged.
For each document category, identify the current authority, readers, writers, publication
rules and dependent records before proposing a transition.

During comparison, one store remains authoritative. Label documents reconstructed from
JSONB as reconstructions where original bytes are unavailable. Verify model versions,
content, authorization, historical exports, retries and recovery against the existing
behavior before requesting cutover.

A cutover decision must identify the revisions affected and account for rollback of newly
written revisions. No pilot model, work package or migration sequence is selected here.

## Interaction with existing decisions

Earlier substantive Product Owner decisions remain in force except where explicitly amended.
The companion revisions propose the reconciliations below for ADRs 0004, 0029, 0030
and 0031. Their inclusion does not approve the proposals as a whole. Separate PO
decisions retain their stated scope. Other rows record migration dependencies and
obligations to preserve. This draft changes no ADR status.

| ADR | Storage impact and retained obligation |
|---|---|
| 0004 | Git replaces authoritative catalog JSONB after cutover. Retain relational identity, tenant scope and lossless content handling. |
| 0013 | Move complete Mapping Collection revisions to Git. Preserve the OSCAL document's mapping semantics, revision checks and member projection. |
| 0017, 0019, 0020 | Reconcile immutable snapshot reads with Git-backed content. Preserve exact historical exports and distinguish editable working data from published versions. |
| 0029 | Preserve authorization, participation history, separation of duties, publisher identity, canonical digest and idempotent publication. |
| 0030 | The revision limits the upstream write prohibition to Technical Repositories. The retention medium for protected external copies remains open. Keep read-only acquisition and selective retention. |
| 0031 | The revision retains ADR 0013 persistence until explicit cutover. Protect the complete relied-on collection, selected relationships and actual source occurrences. |
| 0032 | Preserve the existing “restore without Git” obligation pending an explicit decision on its scope. A remote or local replica alone cannot demonstrate recovery. |

The Product Owner confirmed shared mapping applicability across verified identical
Catalogs. [ADR 0031](0031-cross-source-context.md) proposes the comparison procedure
and eligibility checks. Storage authority alone grants no permission to reuse an
assessment result.

## Consequences and remaining decisions

The application gains native revision history and can integrate with existing Trestle
workflows. It must coordinate two persistence systems, enforce access across both and
restore mutually consistent content and application state.

Before cutover, define the complete-save boundary per model, the cross-store consistency
protocol and a tested recovery procedure covering the entire persistence layer.
The Governance remote may participate in backup operations. Recovery must also cover
required local-only revisions, PostgreSQL, configuration and retained evidence.

This record neither accepts 29.1c4a nor changes existing 29.1c4b obligations.
New migration requirements remain separate. WP-S0 and the roadmap are unchanged.
