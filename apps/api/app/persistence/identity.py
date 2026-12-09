# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.domain.identity.models import (
    ActorKind,
    IdentityAssurance,
    MembershipStatus,
    ReservedIdentityError,
    TenantMembership,
    UserIdentity,
    is_reserved_technical_issuer,
)
from app.persistence.models import TenantMembershipRecord, TenantRecord, UserIdentityRecord

_IDENTITIES = UserIdentityRecord.__table__


def _identity(record: UserIdentityRecord | Mapping[str, Any]) -> UserIdentity:
    if isinstance(record, Mapping):
        values = record
    else:  # attribute access loads expired server defaults
        values = {column.key: getattr(record, column.key) for column in _IDENTITIES.columns}
    return UserIdentity(
        id=values["id"],
        issuer=values["issuer"],
        subject=values["subject"],
        display_name=values["display_name"],
        email=values["email"],
        created_at=values["created_at"],
        updated_at=values["updated_at"],
        actor_kind=ActorKind(values["actor_kind"]),
        identity_assurance=IdentityAssurance(values["identity_assurance"]),
    )


def _membership(record: TenantMembershipRecord) -> TenantMembership:
    return TenantMembership(
        id=record.id,
        tenant_id=record.tenant_id,
        user_id=record.user_id,
        role=record.role,
        status=MembershipStatus(record.status),
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


class SQLIdentityRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_by_id(self, identity_id: UUID) -> UserIdentity | None:
        record = self._session.get(UserIdentityRecord, identity_id)
        return _identity(record) if record is not None else None

    def get_or_create(
        self,
        *,
        issuer: str,
        subject: str,
        display_name: str | None,
        email: str | None,
    ) -> UserIdentity:
        """Resolve a human identity by issuer/subject (ADR 0029 §10, milestone 29.1c1).

        Not an installation-gate participant: an ordinary non-locking lookup, an INSERT of
        a missing identity that writes only keys, display attributes and timestamps (the
        database supplies ``human``/``unattested``), and an UPDATE only when the display
        attributes effectively changed. Issuer, subject, kind and assurance are never
        written. A concurrent first resolution of the same issuer/subject yields one row
        (``ON CONFLICT DO NOTHING`` followed by a fresh READ COMMITTED lookup). Reserved
        technical identities are rejected and never resolved.
        """
        if is_reserved_technical_issuer(issuer):
            raise ReservedIdentityError("Reserved technical identities cannot be resolved.")
        current = self._find(issuer, subject)
        if current is None:
            now = datetime.now(UTC)
            inserted = (
                self._session.execute(
                    insert(_IDENTITIES)
                    .values(
                        id=uuid4(),
                        issuer=issuer,
                        subject=subject,
                        display_name=display_name,
                        email=email,
                        created_at=now,
                        updated_at=now,
                    )
                    .on_conflict_do_nothing(constraint="uq_user_identities_issuer_subject")
                    .returning(*_IDENTITIES.columns)
                )
                .mappings()
                .one_or_none()
            )
            if inserted is not None:
                return _human(_identity(inserted))
            current = self._find(issuer, subject)  # a concurrent resolution inserted it
            if current is None:
                raise RuntimeError("Identity resolution did not find the persisted identity.")
        identity = _human(current)
        if identity.display_name == display_name and identity.email == email:
            return identity
        updated = (
            self._session.execute(
                update(_IDENTITIES)
                .where(
                    _IDENTITIES.c.id == identity.id,
                    _IDENTITIES.c.actor_kind == ActorKind.HUMAN.value,
                    or_(
                        _IDENTITIES.c.display_name.is_distinct_from(display_name),
                        _IDENTITIES.c.email.is_distinct_from(email),
                    ),
                )
                .values(display_name=display_name, email=email, updated_at=datetime.now(UTC))
                .returning(*_IDENTITIES.columns)
            )
            .mappings()
            .one_or_none()
        )
        if updated is not None:
            return _human(_identity(updated))
        refreshed = self._find(issuer, subject)  # a concurrent resolution already updated it
        if refreshed is None:
            raise RuntimeError("Identity resolution lost the persisted identity.")
        return _human(refreshed)

    def _find(self, issuer: str, subject: str) -> UserIdentity | None:
        row = (
            self._session.execute(
                select(_IDENTITIES).where(
                    _IDENTITIES.c.issuer == issuer, _IDENTITIES.c.subject == subject
                )
            )
            .mappings()
            .one_or_none()
        )
        return _identity(row) if row is not None else None


def _human(identity: UserIdentity) -> UserIdentity:
    if identity.actor_kind is not ActorKind.HUMAN:
        raise ReservedIdentityError("Technical identities cannot be resolved.")
    return identity


class SQLMembershipRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get_for_tenant_and_user(self, tenant_id: UUID, user_id: UUID) -> TenantMembership | None:
        statement = select(TenantMembershipRecord).where(
            TenantMembershipRecord.tenant_id == tenant_id,
            TenantMembershipRecord.user_id == user_id,
        )
        record = self._session.scalar(statement)
        return _membership(record) if record is not None else None

    def assign(
        self,
        *,
        tenant_id: UUID,
        user_id: UUID,
        role: str,
        status: str,
    ) -> TenantMembership:
        now = datetime.now(UTC)
        statement = insert(TenantMembershipRecord).values(
            id=uuid4(),
            tenant_id=tenant_id,
            user_id=user_id,
            role=role,
            status=status,
            created_at=now,
            updated_at=now,
        )
        statement = statement.on_conflict_do_update(
            constraint="uq_tenant_memberships_tenant_user",
            set_={"role": role, "status": status, "updated_at": now},
        )
        self._session.execute(statement)
        record = self._session.scalar(
            select(TenantMembershipRecord).where(
                TenantMembershipRecord.tenant_id == tenant_id,
                TenantMembershipRecord.user_id == user_id,
            )
        )
        if record is None:
            raise RuntimeError("Membership upsert did not return a persisted membership.")
        return _membership(record)

    def list_active_for_user(self, user_id: UUID) -> list[tuple[UUID, str, str, str]]:
        statement = (
            select(
                TenantRecord.id, TenantRecord.name, TenantRecord.slug, TenantMembershipRecord.role
            )
            .join(TenantMembershipRecord, TenantMembershipRecord.tenant_id == TenantRecord.id)
            .where(
                TenantMembershipRecord.user_id == user_id,
                TenantMembershipRecord.status == MembershipStatus.ACTIVE.value,
            )
            .order_by(func.lower(TenantRecord.name), TenantRecord.id)
        )
        return [(row[0], row[1], row[2], row[3]) for row in self._session.execute(statement)]
