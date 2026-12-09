# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from collections.abc import Callable
from contextlib import AbstractContextManager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.persistence.command_boundary import (
    CommandAuthorizer,
    CommandBoundary,
    CommandLimits,
    snapshot_read_transaction,
)
from app.persistence.repositories import SQLAlchemyUnitOfWork


@lru_cache(maxsize=1)
def create_session_factory() -> sessionmaker[Session]:
    engine = create_engine(get_settings().get_database_url(), pool_pre_ping=True)
    return sessionmaker(bind=engine, expire_on_commit=False)


def create_unit_of_work_factory() -> Callable[[], SQLAlchemyUnitOfWork]:
    """Gated catalog/tenant unit of work for trusted operator commands (batch bounds)."""
    boundary = create_batch_command_boundary("cli.unit_of_work")
    return lambda: SQLAlchemyUnitOfWork(session_scope=boundary.transaction)


def create_command_boundary(
    operation: str,
    authorize: CommandAuthorizer | None,
    session_factory: Callable[[], Session] | None = None,
) -> CommandBoundary:
    """Interactive (REST) command boundary with the configured bounds."""
    return CommandBoundary(
        session_factory or create_session_factory(),
        CommandLimits.interactive(get_settings()),
        operation=operation,
        authorize=authorize,
    )


def create_batch_command_boundary(
    operation: str, session_factory: Callable[[], Session] | None = None
) -> CommandBoundary:
    """Operator CLI/seed command boundary (larger bounds, trusted caller, no re-authorization)."""
    return CommandBoundary(
        session_factory or create_session_factory(),
        CommandLimits.batch(get_settings()),
        operation=operation,
    )


def read_scope(
    session_factory: Callable[[], Session] | None = None,
) -> Callable[[], AbstractContextManager[Session]]:
    """Ungated, lock-free snapshot read scope for pure read paths."""
    factory = session_factory or create_session_factory()
    return lambda: snapshot_read_transaction(factory)
