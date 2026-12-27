# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

import asyncio
from contextlib import suppress
from functools import lru_cache
from threading import Event
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.dependencies import require_tenant_permission, resolve_tenant_authorization
from app.api.repository_schemas import RegisterSource, UpdateSource
from app.application.git_repositories.technical_repository_service import (
    RepositoryActor,
    TechnicalRepositoryService,
)
from app.application.repository_contracts import (
    RepositoryCatalogs,
    RepositoryError,
    SourceSummary,
    SyncStatus,
)
from app.application.validation.validator_service import ValidatorService
from app.config import get_settings
from app.domain.identity.models import ActorKind, AuthorizedTenantContext, Permission
from app.infrastructure.git.git_adapter import GitAdapter
from app.persistence.command_boundary import CommandLimits
from app.persistence.database import create_session_factory
from app.persistence.identity import SQLIdentityRepository

router = APIRouter(
    prefix="/api/v1/tenants/{tenant_id}/technical-repositories", tags=["repositories"]
)
RequireRead = Annotated[
    AuthorizedTenantContext, Depends(require_tenant_permission(Permission.CATALOG_READ))
]
RequireManage = Annotated[
    AuthorizedTenantContext, Depends(require_tenant_permission(Permission.REPOSITORY_MANAGE))
]
RequireSync = Annotated[
    AuthorizedTenantContext, Depends(require_tenant_permission(Permission.REPOSITORY_SYNC))
]
_NO_STORE = {"Cache-Control": "no-store"}


def _authorize(session: Session, actor: RepositoryActor, permission: Permission) -> bool:
    identity = SQLIdentityRepository(session).get_by_id(actor.user_id)
    return identity is not None and identity.actor_kind is ActorKind.HUMAN and (
        resolve_tenant_authorization(session, tenant_id=actor.tenant_id,
                                     user_id=actor.user_id, permission=permission) is not None
    )


@lru_cache(maxsize=1)
def get_technical_repository_service() -> TechnicalRepositoryService:
    settings = get_settings()
    return TechnicalRepositoryService(
        GitAdapter(), ValidatorService(), settings.repository_policy, create_session_factory(),
        CommandLimits.interactive(settings), _authorize, settings.repository_root,
    )


RepoService = Annotated[TechnicalRepositoryService, Depends(get_technical_repository_service)]


def _actor(context: AuthorizedTenantContext) -> RepositoryActor:
    return RepositoryActor(context.tenant_id, context.membership.user_id)


async def repository_error_handler(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RepositoryError)
    return JSONResponse(status_code=error.status, headers=_NO_STORE,
                        content={"detail": {"code": error.code, "message": str(error)}})


@router.post("", status_code=201)
def register(
    payload: RegisterSource, context: RequireManage, service: RepoService,
) -> SourceSummary:
    return service.register(_actor(context), payload.to_domain())


@router.get("")
def list_sources(
    context: RequireRead, service: RepoService, response: Response,
) -> tuple[SourceSummary, ...]:
    response.headers.update(_NO_STORE)
    return service.list_sources(_actor(context))


@router.get("/{source_id}")
def inspect(
    source_id: UUID,
    context: RequireRead,
    service: RepoService,
    response: Response,
) -> SourceSummary:
    response.headers.update(_NO_STORE)
    return service.inspect(_actor(context), source_id)


@router.put("/{source_id}")
def update(
    source_id: UUID, payload: UpdateSource, context: RequireManage, service: RepoService,
) -> SourceSummary:
    return service.update(_actor(context), source_id, payload.to_domain())


@router.post("/{source_id}/deactivate")
def deactivate(
    source_id: UUID, context: RequireManage, service: RepoService,
    expected_version: Annotated[int, Query(ge=1, le=2_147_483_647)],
) -> SourceSummary:
    return service.deactivate(_actor(context), source_id, expected_version)


@router.post("/{source_id}/sync", status_code=204)
async def sync(
    source_id: UUID, context: RequireSync, service: RepoService, request: Request,
) -> Response:
    cancelled = Event()

    async def monitor() -> None:
        while not await request.is_disconnected():
            await asyncio.sleep(0.05)
        cancelled.set()

    monitor_task = asyncio.create_task(monitor())
    try:
        await asyncio.to_thread(service.synchronize, _actor(context), source_id,
                                cancelled=cancelled.is_set)
        return Response(status_code=204, headers=_NO_STORE)
    finally:
        cancelled.set()
        monitor_task.cancel()
        with suppress(asyncio.CancelledError):
            await monitor_task


@router.get("/{source_id}/sync-status")
def sync_status(
    source_id: UUID, context: RequireRead, service: RepoService, response: Response,
) -> SyncStatus:
    response.headers.update(_NO_STORE)
    return service.status(_actor(context), source_id)


@router.get("/{source_id}/catalogs")
def catalogs(
    source_id: UUID, context: RequireRead, service: RepoService, response: Response,
) -> RepositoryCatalogs:
    response.headers.update(_NO_STORE)
    return service.catalogs(_actor(context), source_id)


@router.get("/{source_id}/catalogs/original", response_class=Response,
            responses={200: {"content": {"application/json": {}}}})
def original(
    source_id: UUID, context: RequireRead, service: RepoService,
    commit: Annotated[str, Query(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")],
    path: Annotated[str, Query(min_length=1, max_length=512)],
) -> Response:
    return Response(service.original(_actor(context), source_id, commit, path),
                    media_type="application/json", headers={**_NO_STORE,
                        "Content-Disposition": 'attachment; filename="catalog.json"',
                        "X-Content-Type-Options": "nosniff",
                    })


