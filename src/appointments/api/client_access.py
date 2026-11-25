"""Who acts on an existing appointment (BR-07, BR-11).

A principal with the `staff` scope acts for the company: no client token, no cutoff, and
the audit actor is the principal. Any other principal acts for a client and must send that
client's `X-Client-Token` (missing, unknown or expired → 401); the audit actor becomes the
client. Another client's appointment is 404.
"""

import uuid
from dataclasses import dataclass
from typing import Annotated

from fastapi import Header
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext
from appointments.db.tenancy import Actor, apply_tenant_context
from appointments.errors import AppError
from appointments.services.client_verification import client_for_token

ClientTokenHeader = Annotated[
    str | None,
    Header(
        alias="X-Client-Token",
        description="Client token from `POST /v1/client-verifications/{id}/check`; "
        "required unless the caller has the `staff` scope",
    ),
]


@dataclass(frozen=True)
class Caller:
    client_id: uuid.UUID | None  # None: staff acting for the company

    @property
    def is_staff(self) -> bool:
        return self.client_id is None


async def resolve_caller(conn: AsyncConnection, ctx: TenantContext, token: str | None) -> Caller:
    if "staff" in ctx.principal.scopes:
        return Caller(None)
    client_id = token and await client_for_token(conn, token, ctx.clock.now())
    if not client_id:
        raise AppError(401, "unauthorized", "a valid X-Client-Token is required")
    await apply_tenant_context(conn, ctx.company_id, Actor("client", str(client_id), "api"))
    return Caller(client_id)
