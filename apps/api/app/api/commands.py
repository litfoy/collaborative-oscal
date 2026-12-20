# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

"""REST adapter for the command transaction boundary (ADR 0029 §10, milestone 29.1b).

Every REST mutation runs through a :class:`CommandBoundary` whose ``authorize`` step
re-evaluates the route's existing tenant-permission policy inside the gated transaction,
and through :func:`run_api_command`, which retries only known deadlock/serialization
rollbacks. Authentication, request parsing and input-only validation stay outside the gate.
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api import dependencies
from app.config import get_settings
from app.domain.identity.models import AuthorizedTenantContext, Permission
from app.persistence.command_boundary import (
    CommandAuthorizationDenied,
    CommandAuthorizer,
    CommandBoundary,
    CommandError,
    CommandLimits,
    CommandOutcomeUnknown,
    run_command,
)


def tenant_command_authorizer(
    context: AuthorizedTenantContext, permission: Permission
) -> CommandAuthorizer:
    """Re-check the stable identity's active membership and permission under the gate."""
    tenant_id = context.tenant_id
    user_id = context.membership.user_id

    def authorize(session: Session) -> None:
        resolved = dependencies.resolve_tenant_authorization(
            session, tenant_id=tenant_id, user_id=user_id, permission=permission
        )
        if resolved is None:
            raise CommandAuthorizationDenied()

    return authorize


def tenant_command_boundary(
    context: AuthorizedTenantContext,
    permission: Permission,
    operation: str,
    session_factory: Callable[[], Session],
) -> CommandBoundary:
    return CommandBoundary(
        session_factory,
        CommandLimits.interactive(get_settings()),
        operation=operation,
        authorize=tenant_command_authorizer(context, permission),
    )


def run_api_command[T](name: str, operation: Callable[[], T]) -> T:
    """Run one REST command with bounded retries of known transient rollbacks."""
    return run_command(operation, limits=CommandLimits.interactive(get_settings()), name=name)


_STATUS = {
    "installation_gate_timeout": 503,
    "command_timeout": 503,
    "command_transient_failure": 503,
    "command_retry_exhausted": 503,
    "command_outcome_unknown": 500,
}


async def command_error_handler(request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, CommandAuthorizationDenied):
        return JSONResponse(status_code=403, content={"detail": "Tenant access denied."})
    assert isinstance(error, CommandError)
    status_code = _STATUS.get(error.code, 503)
    headers = {"Retry-After": "1"} if status_code == 503 else None
    message = (
        "The outcome of the change is unknown. Reload the current state before retrying."
        if isinstance(error, CommandOutcomeUnknown)
        else "The change could not be applied now. Retry later."
    )
    return JSONResponse(
        status_code=status_code,
        content={"detail": {"code": error.code, "message": message}},
        headers=headers,
    )
