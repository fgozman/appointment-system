"""Clients for staff (SPEC 10.2 Staff; scope `staff`): search, read with the no-show count
and restriction (BR-15), and clear a restriction."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.services import clients, no_shows, notifications

router = APIRouter(prefix="/v1", tags=["staff"])

Staff = Annotated[TenantContext, Depends(tenant("staff"))]


class RestrictionOut(BaseModel):
    """The no-show action in force (company default policy); `until` is when the count
    drops below its threshold unless more no-shows are marked."""

    action: Literal["warn", "limit_active", "block"]
    limit: int | None
    until: datetime | None


class ClientOut(BaseModel):
    id: UUID
    phone: str | None
    email: str | None
    name: str | None
    language: str | None
    preferred_channel: Literal["whatsapp", "sms", "email", "chat", "api"] | None
    no_show_count: int
    restriction: RestrictionOut | None
    restriction_cleared_at: datetime | None
    last_activity_at: datetime | None
    created_at: datetime


class ClientQuery(BaseModel):
    phone: str | None = Field(default=None, description="Exact E.164")
    email: str | None = Field(default=None, description="Exact, case-insensitive")
    name: str | None = Field(default=None, max_length=200, description="Substring")
    restricted: bool | None = Field(
        default=None, description="`limit_active` or `block` in force (true) or not (false)"
    )


async def _company(conn: AsyncConnection, ctx: TenantContext) -> tuple[dict[str, Any], ZoneInfo]:
    company = await notifications.company_row(conn, ctx.company_id)
    return company["no_show_policy"], ZoneInfo(company["time_zone"])


def _out(found: clients.Found, tz: ZoneInfo) -> dict[str, Any]:
    row, standing = found.client, found.standing
    restriction = None
    if standing.action is not None:
        until = standing.until and standing.until.astimezone(tz)
        restriction = {"action": standing.action, "limit": standing.limit, "until": until}
    cleared = no_shows.cleared_at(row)
    return {
        **row,
        "phone": row["phone_e164"],
        "no_show_count": standing.count,
        "restriction": restriction,
        "restriction_cleared_at": cleared and cleared.astimezone(tz),
    }


@router.get("/clients", response_model=Page[ClientOut])
async def list_clients(
    query: Annotated[ClientQuery, Query()], ctx: Staff, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    """Clients by creation time; filters combine."""
    after = decode_cursor(cursor, (datetime, UUID))
    filters = clients.Search(query.phone, query.email, query.name, query.restricted)
    async with ctx.transaction() as conn:
        policy, tz = await _company(conn, ctx)
        found = await clients.search(conn, filters, policy, tz, ctx.clock.now(), limit + 1, after)
    items, next_cursor = page(
        found, limit, lambda f: (f.client["created_at"].isoformat(), f.client["id"])
    )
    return {"items": [_out(f, tz) for f in items], "next_cursor": next_cursor}


@router.get("/clients/{client_id}", response_model=ClientOut)
async def get_client(client_id: UUID, ctx: Staff) -> Any:
    async with ctx.transaction() as conn:
        policy, tz = await _company(conn, ctx)
        found = await clients.get_found(conn, client_id, policy, tz, ctx.clock.now())
    return _out(found, tz)


@router.delete("/clients/{client_id}/restriction", response_model=ClientOut)
async def clear_restriction(
    client_id: UUID,
    ctx: Staff,
    excuse: Annotated[
        list[UUID],
        Query(max_length=100, description="No-shows of this client to reclassify as excused"),
    ] = [],  # noqa: B006 - FastAPI copies query defaults
) -> Any:
    """Marks so far stop counting; listed no-shows stay `no_show` but are excused for good
    (`outcome_excused_at`). Anything but this client's no-shows → 422 `invalid_request`."""
    async with ctx.transaction() as conn:
        now = ctx.clock.now()
        await no_shows.clear(conn, client_id, excuse, now)
        policy, tz = await _company(conn, ctx)
        found = await clients.get_found(conn, client_id, policy, tz, now)
    return _out(found, tz)
