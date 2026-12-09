# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""Run the catalog-revision reference lock triggers with owner rights (ADR 0029 29.1b).

The ``lock_*_revision`` trigger functions lock the referenced ``catalog_revisions`` row
``FOR UPDATE`` before a profile import, implementation, mapping member, component
definition source or SSP row references it. Together with the ``protect_*`` triggers on
``catalog_revisions`` this keeps a referenced revision immutable even against writers that
do not take the installation gate. PostgreSQL checks the *invoker's* UPDATE privilege for a
row lock, which forced a lock-only runtime grant on ``catalog_revisions.updated_at``
(TB-ADR29-02).

The functions become ``SECURITY DEFINER`` (owned by the migration role, ``oscal_owner``
under separated credentials) with a fixed ``search_path`` ending in ``pg_temp``. Their
bodies are unchanged: they read one row by key and lock it; they return no data and
perform no write. Business roles still have no EXECUTE on any routine (trigger functions
fire without it). The lock-only runtime grant is removed by ``apply-privileges``.

Revision ID: b7e3d9a1c5f2
Revises: c1a5f9e8d2b4
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b7e3d9a1c5f2"
down_revision: str | Sequence[str] | None = "c1a5f9e8d2b4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

LOCK_FUNCTIONS = (
    "lock_profile_import_revision",
    "lock_implementation_revision",
    "lock_mapping_member_revision",
    "lock_component_definition_source_revision",
    "lock_system_security_plan_revision",
)


def upgrade() -> None:
    for function in LOCK_FUNCTIONS:
        op.execute(
            f"ALTER FUNCTION public.{function}() SECURITY DEFINER SET search_path = public, pg_temp"
        )


def downgrade() -> None:
    for function in LOCK_FUNCTIONS:
        op.execute(f"ALTER FUNCTION public.{function}() SECURITY INVOKER RESET search_path")
