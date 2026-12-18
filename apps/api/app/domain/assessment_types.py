# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Immutable Assessment Plan classification (ADR 0029 §4, §9.6, §11).

The type is relational metadata of an Assessment Plan. Published AP versions inherit it
through a composite foreign key and Assessment Results derive it from their exact pinned AP
version. It is not an OSCAL property in this milestone and is never caller-selectable.
"""

from __future__ import annotations

from enum import StrEnum


class AssessmentType(StrEnum):
    SELF_ASSESSMENT = "self_assessment"
    INDEPENDENCE_CLAIMED = "independence_claimed"
    LEGACY_UNCLASSIFIED = "legacy_unclassified"


# Pre-activation transition (29.1c2, PO decision A): until the ADR 0029 Package 2 coordinated
# activation, the Assessment Plan service classifies every new AP explicitly and server-side
# as legacy_unclassified. Every AP existing at activation is therefore legacy (§13.3) and is
# never presented as a self-assessment or independent assessment. Package 2 replaces this with
# self_assessment and adds the database rejection of legacy/NULL inserts (TB-ADR29-10).
PRE_ACTIVATION_ASSESSMENT_TYPE = AssessmentType.LEGACY_UNCLASSIFIED
