"""API keys (SPEC 10.2): `admin` scope and a user token (BR-23). Secrets are shown once."""

from datetime import datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.domain.policies import unique
from appointments.services import api_keys

router = APIRouter(prefix="/v1", tags=["users and keys"])

KeyAdmin = Annotated[TenantContext, Depends(tenant("admin", user_token_required=True))]
KeyScopes = Annotated[
    list[Literal["admin", "staff", "booking", "conversation"]],
    Field(min_length=1),
    AfterValidator(unique),
]
Origin = Annotated[str, Field(pattern=r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$", max_length=255)]


class ApiKeyOut(BaseModel):
    id: UUID
    name: str
    kind: Literal["secret", "publishable"]
    key_id: str
    scopes: list[str]
    allowed_origins: list[str]
    expires_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    created_by: UUID
    rotated_from_id: UUID | None
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="The full key. Shown only in this response; store it now.")


class ApiKeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=200)]
    kind: Literal["secret", "publishable"]
    scopes: KeyScopes
    expires_at: AwareDatetime | None = Field(
        default=None, description="Default 365 days from now; at most 730 days"
    )
    allowed_origins: Annotated[list[Origin], AfterValidator(unique)] = []


class ApiKeyRotate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    grace_hours: Annotated[int, Field(ge=0, le=720)] = 24


@router.get("/api-keys", response_model=Page[ApiKeyOut])
async def list_api_keys(ctx: KeyAdmin, limit: Limit = 50, cursor: Cursor = None) -> Any:
    """Keys of the company, newest first; never the secrets."""
    after = decode_cursor(cursor, (datetime, UUID))
    async with ctx.transaction() as conn:
        rows = await api_keys.list_keys(conn, limit + 1, after)
    items, next_cursor = page(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=201)
async def create_api_key(
    payload: ApiKeyCreate, request: Request, ctx: KeyAdmin, idempotency_key: IdempotencyKey = None
) -> JSONResponse:
    async def create(conn: AsyncConnection) -> dict[str, Any]:
        key = await api_keys.create(
            conn,
            ctx.services.random,
            ctx.principal,
            ctx.meta.source_ip,
            api_keys.KeyRequest(
                payload.name,
                payload.kind,
                list(payload.scopes),
                list(payload.allowed_origins),
                payload.expires_at,
            ),
            ctx.clock.now(),
        )
        return ApiKeyCreated.model_validate(key).model_dump(mode="json")

    return await create_once(ctx, request, idempotency_key, payload, create)


@router.post("/api-keys/{api_key_id}/rotate", response_model=ApiKeyCreated, status_code=201)
async def rotate_api_key(api_key_id: UUID, payload: ApiKeyRotate, ctx: KeyAdmin) -> Any:
    """New key with the same settings; the old one stays valid for `grace_hours`."""
    async with ctx.transaction() as conn:
        return await api_keys.rotate(
            conn,
            ctx.services.random,
            ctx.principal,
            ctx.meta.source_ip,
            api_key_id,
            timedelta(hours=payload.grace_hours),
            ctx.clock.now(),
        )


@router.delete("/api-keys/{api_key_id}", status_code=204)
async def revoke_api_key(api_key_id: UUID, ctx: KeyAdmin) -> Response:
    async with ctx.transaction() as conn:
        await api_keys.revoke(conn, ctx.principal, ctx.meta.source_ip, api_key_id, ctx.clock.now())
    return Response(status_code=204)
