"""Security events (BR-24): companies read their own; platform admins read all."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.services import security_events

router = APIRouter(prefix="/v1", tags=["users and keys"])


class SecurityEventOut(BaseModel):
    id: UUID
    company_id: UUID | None
    actor_type: Literal["platform_admin", "company_user", "api_key", "system"]
    actor_id: str | None
    event_type: str
    outcome: Literal["success", "failure"]
    source_ip: str | None
    detail: dict[str, Any]
    created_at: datetime


class SecurityEventFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_type: str | None = None
    since: datetime | None = None  # inclusive
    until: datetime | None = None  # exclusive


async def list_page(
    conn: AsyncConnection,
    filters: SecurityEventFilters,
    limit: int,
    cursor: str | None,
    company_id: UUID | None = None,
) -> dict[str, Any]:
    after = decode_cursor(cursor, (datetime, UUID))
    rows = await security_events.list_events(
        conn,
        limit=limit + 1,
        after=after,
        company_id=company_id,
        event_type=filters.event_type,
        since=filters.since,
        until=filters.until,
    )
    for row in rows:
        row["source_ip"] = None if row["source_ip"] is None else str(row["source_ip"])
    items, next_cursor = page(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.get("/security-events", response_model=Page[SecurityEventOut])
async def company_security_events(
    ctx: Annotated[TenantContext, Depends(tenant("admin", user_token_required=True))],
    filters: Annotated[SecurityEventFilters, Query()],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> Any:
    """The company's own security events, newest first."""
    async with ctx.transaction() as conn:
        return await list_page(conn, filters, limit, cursor)
