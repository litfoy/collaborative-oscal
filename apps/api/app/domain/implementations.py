# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class ImplementationStatus(StrEnum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    IMPLEMENTED = "implemented"
    NOT_APPLICABLE = "not_applicable"


class ResponsibilityKind(StrEnum):
    ACCOUNTABLE = "accountable"
    RESPONSIBLE = "responsible"
    PARTICIPANT = "participant"


class OscalImplementationStatus(StrEnum):
    IMPLEMENTED = "implemented"
    PARTIAL = "partial"
    PLANNED = "planned"
    ALTERNATIVE = "alternative"
    NOT_APPLICABLE = "not-applicable"


@dataclass(frozen=True, slots=True)
class Responsibility:
    """Logical identity of an operational responsibility assignment.

    Equal values denote the same logical assignment. A persisted assignment additionally has
    a stable ID that permanently fixes these attributes (ADR 0029 §6 D1); changing any of
    them is a removal plus a new assignment with a fresh ID.
    """

    kind: ResponsibilityKind
    user_id: UUID | None
    role: str


class DuplicateResponsibility(ValueError):
    """The same logical assignment appears more than once."""


@dataclass(frozen=True, slots=True)
class AssignmentChanges[T]:
    """Difference between active assignments (keyed by ``T``) and a requested set."""

    retained: tuple[T, ...]
    removed: tuple[T, ...]
    added: tuple[Responsibility, ...]

    @property
    def changed(self) -> bool:
        return bool(self.removed or self.added)


def ensure_unique_responsibilities(responsibilities: Sequence[Responsibility]) -> None:
    """Reject duplicate logical assignments instead of silently deduplicating them."""
    if len(set(responsibilities)) != len(responsibilities):
        raise DuplicateResponsibility("Responsibilities must be unique.")


def diff_responsibilities[T](
    active: Sequence[tuple[T, Responsibility]], requested: Sequence[Responsibility]
) -> AssignmentChanges[T]:
    """Compute the logical assignment difference; order alone is never a change.

    ``active`` pairs each active assignment's key (for example its stable ID) with its logical
    identity. Unchanged assignments are retained (same key, no write), missing ones removed and
    new ones added in request order.
    """
    ensure_unique_responsibilities(requested)
    by_identity: dict[Responsibility, T] = {}
    for key, responsibility in active:
        if responsibility in by_identity:
            raise DuplicateResponsibility("Active assignments must be unique.")
        by_identity[responsibility] = key
    wanted = set(requested)
    return AssignmentChanges(
        retained=tuple(key for key, item in active if item in wanted),
        removed=tuple(key for key, item in active if item not in wanted),
        added=tuple(item for item in requested if item not in by_identity),
    )


@dataclass(frozen=True, slots=True)
class ImplementationInformation:
    description: str
    status: ImplementationStatus
    evidence_references: list[str]
    responsibilities: list[Responsibility]
    oscal_implementation_status: OscalImplementationStatus | None = None
    oscal_status_explanation: str | None = None


@dataclass(frozen=True, slots=True)
class ControlImplementation:
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    profile_id: UUID | None
    profile_import_id: UUID | None
    catalog_id: UUID
    revision_id: UUID
    oscal_control_id: str
    description: str
    status: ImplementationStatus
    evidence_references: list[str]
    responsibilities: list[Responsibility]
    created_by: UUID
    updated_by: UUID
    created_at: datetime
    updated_at: datetime
    concurrency_version: int
    system_id: UUID | None = None
    system_component_id: UUID | None = None
    oscal_implementation_status: OscalImplementationStatus | None = None
    oscal_status_explanation: str | None = None
