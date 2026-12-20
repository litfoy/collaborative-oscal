# SPDX-License-Identifier: Apache-2.0
# Copyright The Collaborative OSCAL Authors.

from collections.abc import Callable
from dataclasses import dataclass
from hmac import compare_digest
from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.application.authorization import AuthorizationService
from app.application.identity import IdentityService
from app.authentication.demo import (
    DEMO_ISSUER,
    DEMO_MEMBERSHIP_ID,
    DEMO_NAME,
    DEMO_SUBJECT,
    DEMO_TENANT_ID,
    DEMO_USER_ID,
    demo_state_valid,
)
from app.authentication.tokens import (
    AccessTokenValidator,
    AuthenticationConfigurationError,
    IdentityProviderUnavailable,
    InvalidAccessToken,
    get_access_token_validator,
)
from app.config import get_settings
from app.domain.identity.models import (
    ActorKind,
    AuthorizedTenantContext,
    Permission,
    ReservedIdentityError,
    TenantRole,
    UserIdentity,
    is_reserved_technical_issuer,
)
from app.persistence.database import create_session_factory
from app.persistence.identity import SQLIdentityRepository, SQLMembershipRepository

bearer_security = HTTPBearer(auto_error=False, bearerFormat="JWT")


@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    issuer: str
    subject: str
    display_name: str | None
    email: str | None


def get_current_principal(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_security),
) -> AuthenticatedPrincipal:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    settings = get_settings()
    if settings.auth_mode == "demo":
        if not settings.demo_auth_secret or not compare_digest(
            credentials.credentials.encode("utf-8"), settings.demo_auth_secret.encode("utf-8")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid access token.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return AuthenticatedPrincipal(DEMO_ISSUER, DEMO_SUBJECT, DEMO_NAME, None)

    try:
        validator: AccessTokenValidator = get_access_token_validator()
        claims = validator.validate(credentials.credentials)
    except InvalidAccessToken as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid access token.",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except (AuthenticationConfigurationError, IdentityProviderUnavailable) as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication service is unavailable.",
        ) from exc

    name = claims.get("name")
    email = claims.get("email")
    return AuthenticatedPrincipal(
        issuer=claims["iss"],
        subject=claims["sub"],
        display_name=name if isinstance(name, str) and len(name) <= 255 else None,
        email=(
            email
            if claims.get("email_verified") is True and isinstance(email, str) and len(email) <= 320
            else None
        ),
    )


def _rejected_identity() -> HTTPException:
    # Same response as an invalid token: no hint that a reserved identity exists.
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid access token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_identity(
    principal: AuthenticatedPrincipal = Depends(get_current_principal),
) -> UserIdentity:
    """Resolve the trusted internal actor (ADR 0029 §2, §10).

    Identity resolution is deliberately *not* an installation-gate participant: a short
    READ COMMITTED transaction with a non-locking lookup, an insert of a missing human
    identity or an update of changed display attributes. Technical identities can never
    authenticate here.
    """
    if is_reserved_technical_issuer(principal.issuer):
        raise _rejected_identity()
    with create_session_factory().begin() as session:
        if isinstance(session.get_bind(), Engine):
            # Fresh statement snapshots: a concurrent first resolution becomes visible.
            session.connection(execution_options={"isolation_level": "READ COMMITTED"})
        if get_settings().auth_mode == "demo":
            if (
                principal.issuer != DEMO_ISSUER
                or principal.subject != DEMO_SUBJECT
                or not demo_state_valid(session)
            ):
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Demo identity is not provisioned or has conflicting authorization.",
                )
            identity = SQLIdentityRepository(session).get_by_id(DEMO_USER_ID)
            if identity is None:
                raise HTTPException(status_code=503, detail="Demo identity is unavailable.")
            if identity.actor_kind is not ActorKind.HUMAN:
                raise _rejected_identity()
            return identity
        try:
            return IdentityService(SQLIdentityRepository(session)).resolve_identity(
                issuer=principal.issuer,
                subject=principal.subject,
                display_name=principal.display_name,
                email=principal.email,
            )
        except ReservedIdentityError as error:
            raise _rejected_identity() from error


def resolve_tenant_authorization(
    session: Session, *, tenant_id: UUID, user_id: UUID, permission: Permission
) -> AuthorizedTenantContext | None:
    """The existing tenant-permission policy, evaluated on the caller's Session.

    Used by the route dependency (early, ungated rejection) and again inside every REST
    command transaction after the installation gate (ADR 0029 §10), so a route decision
    is never the authoritative input of a mutation.
    """
    demo = get_settings().auth_mode == "demo"
    if demo and tenant_id != DEMO_TENANT_ID:
        return None
    context = AuthorizationService().resolve_tenant_context(
        SQLMembershipRepository(session),
        tenant_id=tenant_id,
        user_id=user_id,
        required_permission=permission,
    )
    if (
        demo
        and context is not None
        and (
            context.membership.id != DEMO_MEMBERSHIP_ID
            or context.membership.role != TenantRole.CATALOG_EDITOR
        )
    ):
        return None
    return context


def require_tenant_permission(
    permission: Permission,
) -> Callable[..., AuthorizedTenantContext]:
    def dependency(
        tenant_id: UUID,
        identity: UserIdentity = Depends(get_current_identity),
    ) -> AuthorizedTenantContext:
        if get_settings().auth_mode == "demo" and tenant_id != DEMO_TENANT_ID:
            raise HTTPException(status_code=403, detail="Tenant access denied.")
        with create_session_factory().begin() as session:
            context = resolve_tenant_authorization(
                session, tenant_id=tenant_id, user_id=identity.id, permission=permission
            )
        if context is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tenant access denied.",
            )
        return context

    return dependency
