"""Authentication, scope checks and tenant context as FastAPI dependencies (SPEC 10.4).

Every route declares its scopes with `require(...)` or `tenant(...)`; handlers never check
roles themselves. The company comes only from the principal.
"""

import uuid
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.auth.errors import AccessDenied, AuthenticationFailed
from appointments.auth.principal import Principal, Scope
from appointments.container import Services
from appointments.ports.clock import Clock

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="bearer",
    description="JWT access token from the identity provider, or an API key (`apk_...`).",
)


def get_services(request: Request) -> Services:
    services: Services = request.app.state.services
    return services


ServicesDep = Annotated[Services, Depends(get_services)]


async def get_principal(
    services: ServicesDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Security(bearer_scheme)],
) -> Principal:
    if credentials is None or not credentials.credentials:
        raise AuthenticationFailed()
    return await services.resolver.resolve(credentials.credentials)


def require(
    *scopes: Scope, user_token_required: bool = False
) -> Callable[..., Awaitable[Principal]]:
    """Any one of `scopes` is enough; no scopes means any authenticated principal."""

    async def dependency(principal: Annotated[Principal, Depends(get_principal)]) -> Principal:
        if scopes and principal.scopes.isdisjoint(scopes):
            raise AccessDenied("insufficient_scope")
        if user_token_required and not principal.is_user:
            raise AccessDenied("user_token_required")
        return principal

    return dependency


@dataclass(frozen=True)
class TenantContext:
    principal: Principal
    company_id: uuid.UUID
    services: Services

    @property
    def clock(self) -> Clock:
        return self.services.clock

    def transaction(self) -> AbstractAsyncContextManager[AsyncConnection]:
        """A transaction with `app.company_id` set from the principal (RLS)."""
        return self.services.database.tenant(self.company_id, self.principal.actor)


def tenant(
    *scopes: Scope, user_token_required: bool = False
) -> Callable[..., Awaitable[TenantContext]]:
    checked = require(*scopes, user_token_required=user_token_required)

    async def dependency(
        principal: Annotated[Principal, Depends(checked)], services: ServicesDep
    ) -> TenantContext:
        if principal.company_id is None:
            raise AccessDenied("insufficient_scope")
        return TenantContext(principal, principal.company_id, services)

    return dependency
