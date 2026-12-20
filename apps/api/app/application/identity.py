# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from typing import Protocol

from app.domain.identity.models import (
    ActorKind,
    ReservedIdentityError,
    UserIdentity,
    is_reserved_technical_issuer,
)


class IdentityRepository(Protocol):
    def get_or_create(
        self,
        *,
        issuer: str,
        subject: str,
        display_name: str | None,
        email: str | None,
    ) -> UserIdentity: ...


class IdentityService:
    """Trusted identity resolution for authentication adapters (ADR 0029 §2, §10).

    Resolves only human identities. It confers no membership, role or assurance: a valid
    token never changes ``identity_assurance``, and reserved technical identities are
    rejected before and after persistence.
    """

    def __init__(self, identities: IdentityRepository) -> None:
        self._identities = identities

    def resolve_identity(
        self,
        *,
        issuer: str,
        subject: str,
        display_name: str | None,
        email: str | None,
    ) -> UserIdentity:
        if is_reserved_technical_issuer(issuer):
            raise ReservedIdentityError("Reserved technical identities cannot be resolved.")
        identity = self._identities.get_or_create(
            issuer=issuer,
            subject=subject,
            display_name=display_name,
            email=email,
        )
        if identity.actor_kind is not ActorKind.HUMAN:
            raise ReservedIdentityError("Technical identities cannot be resolved.")
        return identity
