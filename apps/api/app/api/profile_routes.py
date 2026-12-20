# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from typing import Annotated
from uuid import UUID, uuid4

from collaborative_oscal_oscal.profile import (
    ProfileDocumentValidationError,
    validate_profile_document,
)
from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from fastapi.responses import JSONResponse

from app.api.catalog_schemas import ErrorResponse
from app.api.commands import run_api_command, tenant_command_boundary
from app.api.dependencies import require_tenant_permission
from app.api.profile_schemas import (
    ProfileCreateRequest,
    ProfileListResponse,
    ProfileResponse,
    ProfileUpdateRequest,
    ProfileValidationErrorResponse,
)
from app.application.profiles import (
    InvalidProfileSelection,
    ProfileService,
    StaleProfileUpdate,
)
from app.config import get_settings
from app.domain.errors import EntityNotFoundError
from app.domain.identity.models import AuthorizedTenantContext, Permission
from app.domain.profiles.models import ProfileImport
from app.persistence.database import create_session_factory, read_scope

router = APIRouter(prefix="/api/v1")

AUTH_ERRORS: dict[int | str, dict] = {
    401: {"model": ErrorResponse, "description": "Authentication required or invalid token."},
    403: {"model": ErrorResponse, "description": "Tenant access or permission denied."},
}
NOT_FOUND = {404: {"model": ErrorResponse, "description": "Resource not found in the tenant."}}

require_profile_read = require_tenant_permission(Permission.CATALOG_READ)
require_profile_write = require_tenant_permission(Permission.CATALOG_WRITE)
ProfileReadContext = Annotated[AuthorizedTenantContext, Depends(require_profile_read)]
ProfileWriteContext = Annotated[AuthorizedTenantContext, Depends(require_profile_write)]
ProfileId = Annotated[UUID, Path(description="Profile identifier within the tenant.")]


def get_profile_service() -> ProfileService:
    return ProfileService(read_scope(create_session_factory()))


def get_profile_commands(context: ProfileWriteContext) -> ProfileService:
    return ProfileService(
        tenant_command_boundary(
            context, Permission.CATALOG_WRITE, "profiles", create_session_factory()
        )
    )


Service = Annotated[ProfileService, Depends(get_profile_service)]
Commands = Annotated[ProfileService, Depends(get_profile_commands)]


def _page_params(
    limit: int | None = None,
    offset: int = 0,
) -> tuple[int, int]:
    settings = get_settings()
    resolved = settings.api_page_size_default if limit is None else limit
    if resolved > settings.api_page_size_max:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"limit must not exceed {settings.api_page_size_max}.",
        )
    return resolved, offset


def _not_found(error: EntityNotFoundError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(error))


def _stale(error: StaleProfileUpdate) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "stale_update",
            "profile_id": str(error.profile_id),
            "expected_version": error.expected_version,
            "current_version": error.current_version,
        },
    )


@router.get(
    "/tenants/{tenant_id}/profiles",
    response_model=ProfileListResponse,
    responses=AUTH_ERRORS,
    tags=["profiles"],
    summary="List profiles in a tenant",
)
def list_profiles(
    context: ProfileReadContext,
    service: Service,
    limit: Annotated[int | None, Query(ge=1)] = None,
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> ProfileListResponse:
    limit, offset = _page_params(limit, offset)
    page = service.list(context.tenant_id, limit=limit, offset=offset)
    return ProfileListResponse(
        items=[ProfileResponse.from_profile(profile) for profile in page.items],
        total=page.total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/tenants/{tenant_id}/profiles",
    response_model=ProfileResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        **AUTH_ERRORS,
        **NOT_FOUND,
        409: {"model": ErrorResponse, "description": "Profile changed after it was loaded."},
        422: {"model": ProfileValidationErrorResponse, "description": "Invalid profile input."},
    },
    tags=["profiles"],
    summary="Create a profile selecting controls from an immutable catalog revision",
)
def create_profile(
    context: ProfileWriteContext, service: Commands, request: ProfileCreateRequest
) -> ProfileResponse:
    imports = (
        [
            ProfileImport(item.id or uuid4(), item.catalog_id, item.revision_id, item.control_ids)
            for item in request.imports
        ]
        if request.imports is not None
        else None
    )
    try:
        profile = run_api_command(
            "profiles.create",
            lambda: service.create(
                context.tenant_id,
                request.catalog_id,
                request.revision_id,
                request.title,
                request.control_ids,
                request.description,
                imports=imports,
                oscal_version=request.oscal_version,
            ),
        )
    except EntityNotFoundError as error:
        raise _not_found(error) from error
    except (InvalidProfileSelection, ProfileDocumentValidationError) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
        ) from error
    return ProfileResponse.from_profile(profile)


@router.get(
    "/tenants/{tenant_id}/profiles/{profile_id}",
    response_model=ProfileResponse,
    responses={**AUTH_ERRORS, **NOT_FOUND},
    tags=["profiles"],
    summary="Get profile metadata and its source reference",
)
def get_profile(
    context: ProfileReadContext, service: Service, profile_id: ProfileId
) -> ProfileResponse:
    try:
        return ProfileResponse.from_profile(service.get(context.tenant_id, profile_id))
    except EntityNotFoundError as error:
        raise _not_found(error) from error


@router.get(
    "/tenants/{tenant_id}/profiles/{profile_id}/export",
    responses={**AUTH_ERRORS, **NOT_FOUND},
    tags=["profiles"],
    summary="Export a profile as OSCAL JSON",
)
def export_profile(
    context: ProfileReadContext, service: Service, profile_id: ProfileId
) -> JSONResponse:
    try:
        profile = service.get(context.tenant_id, profile_id)
        validate_profile_document(profile.document)
    except EntityNotFoundError as error:
        raise _not_found(error) from error
    except ProfileDocumentValidationError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
        ) from error
    return JSONResponse(content=profile.document)


@router.put(
    "/tenants/{tenant_id}/profiles/{profile_id}",
    response_model=ProfileResponse,
    responses={
        **AUTH_ERRORS,
        **NOT_FOUND,
        422: {"model": ProfileValidationErrorResponse, "description": "Invalid profile input."},
    },
    tags=["profiles"],
    summary="Update profile title and selected controls",
)
def update_profile(
    context: ProfileWriteContext,
    service: Commands,
    profile_id: ProfileId,
    request: ProfileUpdateRequest,
) -> ProfileResponse:
    imports = (
        [
            ProfileImport(item.id or uuid4(), item.catalog_id, item.revision_id, item.control_ids)
            for item in request.imports
        ]
        if request.imports is not None
        else None
    )
    try:
        profile = run_api_command(
            "profiles.update",
            lambda: service.update(
                context.tenant_id,
                profile_id,
                request.expected_version,
                request.title,
                request.control_ids,
                request.description,
                imports=imports,
            ),
        )
    except EntityNotFoundError as error:
        raise _not_found(error) from error
    except StaleProfileUpdate as error:
        raise _stale(error) from error
    except (InvalidProfileSelection, ProfileDocumentValidationError) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(error)
        ) from error
    return ProfileResponse.from_profile(profile)
