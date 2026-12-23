# Architecture Decision Records

Some ADRs were written before implementation to set guardrails. Others were
written during implementation, when the AI ran into problems that hadn't been
anticipated and a decision was needed. A few document consequences that
became clear only afterwards. All are kept here because decisions emerge
throughout development, not just at the start.

The formatting of all ADRs was done by AI.

## External OSCAL interoperability and cross-functional governance

| ADR | Status | Decision for review |
|---|---|---|
| [0030: External OSCAL sources and read-only Git integration](0030-external-oscal-sources.md) | Proposed | Which source bytes and dependencies may be acquired, retained and read? |
| [0031: Cross-source relationships and historical assessment context](0031-cross-source-context.md) | Proposed | Which mapping entries were relied upon, and what survives later edits? |
| [0032: External Assessment Results and governance interpretation](0032-external-assessment-results.md) | Proposed | How does a human cite a producer record and publish a distinct native assessment? |

The Product Owner confirmed interoperability decisions 1–14, including full
multi-pair preservation and authorization (0031). These numbers are distinct
from ADR 0029's D-series. The three proposals above and the **2026-12-23
proposed amendments** to [0013](0013-oscal-control-mappings.md) (mapping
preservation), [0020](0020-assessment-results.md) (AR identity) and
[0029](0029-alpha-authorization-types-provenance.md) (authorization, participation
and reuse) still await formal Product Owner approval. The original Accepted
0013 and 0020 and Approved 0029 remain in force. [0024](0024-compliance-explorer-read-model.md)
and [0026](0026-alpha-ui.md) remain Proposed.

**Review boundary (11).** [29.1c4a](../architecture/participation-journal.md)
remains unaccepted. Complete and independently review it first;
prioritize the full January 2027 showcase under pre-activation restrictions,
then resume 29.1c4b unchanged. Review the publication design (WP-S7) during
WP-S0 before implementing sources or evidence. This sequence changes no scope,
acceptance or activation status and is not implementation authorization.
## Proposals under review

These drafts have no assigned ADR numbers. They do not change accepted decisions or authorize implementation.

1. [Read-only use of external OSCAL documents](proposals/external-oscal.md)
2. [Relational control mappings and historical assessment context](proposals/control-mappings.md)
