# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Actor kind and identity assurance on user identities (ADR 0029 §2, §11; milestone 29.1c1).

Adds two classification columns with **database** defaults and closed CHECKs:

* ``actor_kind`` (``human`` | ``technical``), default ``human``;
* ``identity_assurance`` (``unattested`` | ``distinct`` | ``ambiguous``), default
  ``unattested``.

Every pre-existing identity therefore becomes ``human``/``unattested`` (ADR 0029 §11). On
PostgreSQL 11+ adding a NOT NULL column with a constant default is a catalog-only change:
no row is rewritten, so IDs, issuer/subject, display attributes, timestamps, memberships and
every attribution reference stay unchanged. No identity is merged, reclassified, attested
or deleted, and no historical OSCAL document is touched.

Relational invariants:

* ``ck_user_identities_reserved_technical_issuer``: ``technical`` iff the issuer is the
  reserved ``urn:collaborative-oscal:technical`` (exact for technical rows; any case variant
  is rejected for human rows).
* ``ck_user_identities_technical_assurance``: technical actors carry no personal assurance.
* Trigger ``trg_user_identity_keys_immutable``: ``id``, ``issuer``, ``subject`` and
  ``actor_kind`` cannot change for any role (no human/technical conversion).

**Preflight (fail closed, no repair).** The upgrade aborts with a finding when an existing
identity uses the reserved technical issuer (any letter case), when the issuer/subject
unique key is missing, when duplicate issuer/subject pairs exist, or when memberships
reference missing identities.

Revision ID: c8d1e4f7a2b9
Revises: b7e3d9a1c5f2
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8d1e4f7a2b9"
down_revision: str | Sequence[str] | None = "b7e3d9a1c5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TECHNICAL_ISSUER = "urn:collaborative-oscal:technical"


class IdentityPreflightError(RuntimeError):
    """Existing identity data is incompatible with the ADR 0029 identity contract."""


def _preflight(connection: sa.Connection) -> None:
    findings: list[str] = []
    reserved = (
        connection.execute(
            sa.text("SELECT id FROM user_identities WHERE lower(issuer) = :issuer ORDER BY id"),
            {"issuer": TECHNICAL_ISSUER},
        )
        .scalars()
        .all()
    )
    if reserved:
        findings.append(
            f"{len(reserved)} existing identit{'y uses' if len(reserved) == 1 else 'ies use'} "
            f"the reserved technical issuer {TECHNICAL_ISSUER!r} "
            f"(ids: {', '.join(str(value) for value in reserved)})"
        )
    unique_key = connection.execute(
        sa.text(
            "SELECT count(*) FROM pg_constraint c "
            "JOIN pg_class t ON t.oid = c.conrelid "
            "WHERE t.oid = to_regclass('user_identities') AND c.contype = 'u' "
            "AND c.conname = 'uq_user_identities_issuer_subject'"
        )
    ).scalar_one()
    if unique_key != 1:
        findings.append("unique key uq_user_identities_issuer_subject is missing")
    duplicates = connection.execute(
        sa.text(
            "SELECT count(*) FROM (SELECT 1 FROM user_identities "
            "GROUP BY issuer, subject HAVING count(*) > 1) d"
        )
    ).scalar_one()
    if duplicates:
        findings.append(f"{duplicates} duplicate issuer/subject pairs exist")
    orphans = connection.execute(
        sa.text(
            "SELECT count(*) FROM tenant_memberships m "
            "WHERE NOT EXISTS (SELECT 1 FROM user_identities i WHERE i.id = m.user_id)"
        )
    ).scalar_one()
    if orphans:
        findings.append(f"{orphans} tenant memberships reference missing identities")
    if findings:
        raise IdentityPreflightError(
            "Identity preflight failed (ADR 0029 §2/§11); nothing was changed. Resolve "
            "explicitly, never by automatic reclassification, merge or deletion: "
            + "; ".join(findings)
            + "."
        )


def upgrade() -> None:
    _preflight(op.get_bind())
    op.add_column(
        "user_identities",
        sa.Column(
            "actor_kind", sa.String(length=16), nullable=False, server_default=sa.text("'human'")
        ),
    )
    op.add_column(
        "user_identities",
        sa.Column(
            "identity_assurance",
            sa.String(length=16),
            nullable=False,
            server_default=sa.text("'unattested'"),
        ),
    )
    op.create_check_constraint(
        "ck_user_identities_actor_kind",
        "user_identities",
        "actor_kind IN ('human', 'technical')",
    )
    op.create_check_constraint(
        "ck_user_identities_identity_assurance",
        "user_identities",
        "identity_assurance IN ('unattested', 'distinct', 'ambiguous')",
    )
    op.create_check_constraint(
        "ck_user_identities_reserved_technical_issuer",
        "user_identities",
        f"CASE WHEN actor_kind = 'technical' THEN issuer = '{TECHNICAL_ISSUER}' "
        f"ELSE lower(issuer) <> '{TECHNICAL_ISSUER}' END",
    )
    op.create_check_constraint(
        "ck_user_identities_technical_assurance",
        "user_identities",
        "actor_kind = 'human' OR identity_assurance = 'unattested'",
    )
    # Identity keys and kind are immutable for every role, not only through runtime ACLs.
    # The function reads no table, so it needs no definer rights; its search_path is fixed.
    op.execute(
        """
        CREATE FUNCTION protect_user_identity_keys() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            IF NEW.id IS DISTINCT FROM OLD.id
               OR NEW.issuer IS DISTINCT FROM OLD.issuer
               OR NEW.subject IS DISTINCT FROM OLD.subject
               OR NEW.actor_kind IS DISTINCT FROM OLD.actor_kind THEN
                RAISE EXCEPTION 'User identity keys and actor kind are immutable';
            END IF;
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_user_identity_keys_immutable
        BEFORE UPDATE ON user_identities
        FOR EACH ROW EXECUTE FUNCTION protect_user_identity_keys()
        """
    )


def downgrade() -> None:
    connection = op.get_bind()
    classified = connection.execute(
        sa.text(
            "SELECT count(*) FROM user_identities "
            "WHERE actor_kind <> 'human' OR identity_assurance <> 'unattested'"
        )
    ).scalar_one()
    if classified:
        raise IdentityPreflightError(
            f"Refusing to drop identity classification: {classified} identities are technical "
            "or carry assurance other than 'unattested'."
        )
    op.execute("DROP TRIGGER trg_user_identity_keys_immutable ON user_identities")
    op.execute("DROP FUNCTION protect_user_identity_keys()")
    for name in (
        "ck_user_identities_technical_assurance",
        "ck_user_identities_reserved_technical_issuer",
        "ck_user_identities_identity_assurance",
        "ck_user_identities_actor_kind",
    ):
        op.drop_constraint(name, "user_identities", type_="check")
    op.drop_column("user_identities", "identity_assurance")
    op.drop_column("user_identities", "actor_kind")
