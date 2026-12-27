# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID


class TenantRole(StrEnum):
    TENANT_ADMIN = "tenant_admin"
    CATALOG_EDITOR = "catalog_editor"
    VIEWER = "viewer"


class MembershipStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"


class Permission(StrEnum):
    TENANT_READ = "tenant:read"
    TENANT_MANAGE = "tenant:manage"
    CATALOG_READ = "catalog:read"
    CATALOG_WRITE = "catalog:write"
    CATALOG_IMPORT = "catalog:import"
    REPOSITORY_MANAGE = "repository:manage"
    REPOSITORY_SYNC = "repository:sync"


#: Reserved issuer of technical actors (ADR 0029 §2). Never an OIDC or demo issuer.
TECHNICAL_ACTOR_ISSUER = "urn:collaborative-oscal:technical"


class ActorKind(StrEnum):
    """Immutable kind of an internal actor (ADR 0029 §2).

    ``human`` means a non-technical account; it is not proof that a natural person is
    behind it. ``technical`` actors use :data:`TECHNICAL_ACTOR_ISSUER` and a fixed
    purpose-specific subject; they cannot authenticate through the API.
    """

    HUMAN = "human"
    TECHNICAL = "technical"


class IdentityAssurance(StrEnum):
    """Installation-wide identity assurance of a human identity (ADR 0029 §2).

    ``unattested`` is the database default for every OIDC-resolved and pre-existing
    identity. ``distinct`` and ``ambiguous`` are set only by global assurance
    administration (ADR 0029 Package 2); they are never inferred from e-mail, display name,
    issuer, tenant role or successful authentication.
    """

    UNATTESTED = "unattested"
    DISTINCT = "distinct"
    AMBIGUOUS = "ambiguous"


class TechnicalActorPurpose(StrEnum):
    """Reserved subjects of future fixed technical actors (not provisioned in 29.1c1)."""

    DEMO_SEED = "demo-seed"
    DEMO_PROVISIONER = "demo-provisioner"


def is_reserved_technical_issuer(issuer: str) -> bool:
    """True for the reserved technical issuer, compared case-insensitively (fail closed)."""
    return issuer.casefold() == TECHNICAL_ACTOR_ISSUER


class ReservedIdentityError(Exception):
    """A technical or reserved identity was presented to a human identity path.

    Technical identities cannot authenticate through the API or be resolved by ordinary
    identity resolution (ADR 0029 §2). Adapters map this to an authentication failure.
    """


@dataclass(frozen=True, slots=True)
class UserIdentity:
    id: UUID
    issuer: str
    subject: str
    display_name: str | None
    email: str | None
    created_at: datetime
    updated_at: datetime
    actor_kind: ActorKind
    identity_assurance: IdentityAssurance

    def __post_init__(self) -> None:
        technical = self.actor_kind is ActorKind.TECHNICAL
        if technical != is_reserved_technical_issuer(self.issuer) or (
            technical and self.issuer != TECHNICAL_ACTOR_ISSUER
        ):
            raise ValueError("Actor kind and reserved technical issuer are inconsistent.")
        if technical and self.identity_assurance is not IdentityAssurance.UNATTESTED:
            raise ValueError("Technical actors carry no personal identity assurance.")

    @property
    def attested_distinct_person(self) -> bool:
        """Attested personal account (input fact only; not an SoD or independence result).

        Technical actors never qualify, regardless of any other field.
        """
        return (
            self.actor_kind is ActorKind.HUMAN
            and self.identity_assurance is IdentityAssurance.DISTINCT
        )


@dataclass(frozen=True, slots=True)
class TenantMembership:
    id: UUID
    tenant_id: UUID
    user_id: UUID
    role: str
    status: MembershipStatus
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AuthorizedTenantContext:
    tenant_id: UUID
    membership: TenantMembership
    permissions: frozenset[Permission]

    def permits(self, permission: Permission) -> bool:
        return permission in self.permissions


@dataclass(frozen=True, slots=True)
class TenantAccess:
    """A tenant the user may access, derived only from persisted active memberships."""

    tenant_id: UUID
    name: str
    slug: str
    role: TenantRole
    permissions: frozenset[Permission]
