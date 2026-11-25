"""Company users (SPEC 10.2): `admin` scope and a user token (BR-23)."""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.api.schemas import CompanyUserOut
from appointments.domain.policies import Email, unique
from appointments.services import company_settings, company_users, security_events

router = APIRouter(prefix="/v1", tags=["users and keys"])

UserAdmin = Annotated[TenantContext, Depends(tenant("admin", user_token_required=True))]
Roles = Annotated[
    list[Literal["company_admin", "staff"]], Field(min_length=1), AfterValidator(unique)
]


class UserInvite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email
    roles: Roles


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    roles: Roles | SkipJsonSchema[None] = None
    status: Literal["active", "disabled"] | SkipJsonSchema[None] = None


@router.get("/users", response_model=Page[CompanyUserOut])
async def list_users(ctx: UserAdmin, limit: Limit = 50, cursor: Cursor = None) -> Any:
    after = decode_cursor(cursor, (str, UUID))
    async with ctx.transaction() as conn:
        rows = await company_users.list_users(conn, limit + 1, after)
    items, next_cursor = page(rows, limit, lambda r: (r["email"], r["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.post("/users", response_model=CompanyUserOut, status_code=201)
async def invite_user(
    payload: UserInvite,
    request: Request,
    ctx: UserAdmin,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Invite a user through the identity provider; listed as `invited` until first sign-in."""

    async def create(conn: AsyncConnection) -> dict[str, Any]:
        company = await company_settings.get_settings(conn)
        user = await company_users.invite(
            conn,
            ctx.services.identity_provider,
            company_id=ctx.company_id,
            organization_id=company["idp_organization_id"],
            email=payload.email,
            roles=list(payload.roles),
            now=ctx.clock.now(),
        )
        event = security_events.by(
            ctx.principal,
            "user_invited",
            ctx.company_id,
            ctx.meta.source_ip,
            user_id=str(user["id"]),
            roles=user["roles"],
        )
        await security_events.record(conn, event, ctx.clock.now())
        return CompanyUserOut.model_validate(user).model_dump(mode="json")

    return await create_once(ctx, request, idempotency_key, payload, create)


@router.patch("/users/{user_id}", response_model=CompanyUserOut)
async def change_user(user_id: UUID, patch: UserPatch, ctx: UserAdmin) -> Any:
    """Change roles or disable/re-enable; 422 `last_admin` for the last active admin."""
    async with ctx.transaction() as conn:
        return await company_users.change(
            conn,
            ctx.services.identity_provider,
            ctx.principal,
            ctx.meta.source_ip,
            user_id,
            roles=None if patch.roles is None else list(patch.roles),
            status=patch.status,
            now=ctx.clock.now(),
        )


@router.delete("/users/{user_id}", status_code=204)
async def remove_user(user_id: UUID, ctx: UserAdmin) -> Response:
    """Remove from the company (leaves the organization, account disabled)."""
    async with ctx.transaction() as conn:
        company = await company_settings.get_settings(conn)
        await company_users.remove(
            conn,
            ctx.services.identity_provider,
            ctx.principal,
            ctx.meta.source_ip,
            user_id,
            company["idp_organization_id"],
            ctx.clock.now(),
        )
    return Response(status_code=204)
