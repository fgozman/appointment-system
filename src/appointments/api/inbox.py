"""Staff inbox (SPEC 10.2 Staff; scope `staff`): handoffs and alerts for staff."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.services import inbox

router = APIRouter(prefix="/v1", tags=["staff"])

Staff = Annotated[TenantContext, Depends(tenant("staff"))]
Kind = Literal["handoff", "unconfirmed", "unclear_reply", "past_cutoff", "not_understood"]
Status = Literal["open", "closed"]


class InboxItemOut(BaseModel):
    id: UUID
    kind: Kind
    status: Status
    client_id: UUID | None
    appointment_id: UUID | None
    session_id: UUID | None
    summary: str
    created_at: datetime
    closed_at: datetime | None
    closed_by_type: Literal["company_user", "api_key"] | None
    closed_by_id: str | None
    close_note: str | None


class InboxQuery(BaseModel):
    status: Status | None = None
    kind: Kind | None = None


class CloseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str | None = Field(default=None, max_length=2000)


@router.get("/inbox-items", response_model=Page[InboxItemOut])
async def list_inbox_items(
    query: Annotated[InboxQuery, Query()], ctx: Staff, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    """Newest first."""
    after = decode_cursor(cursor, (datetime, UUID))
    async with ctx.transaction() as conn:
        rows = await inbox.list_items(
            conn, status=query.status, kind=query.kind, limit=limit + 1, after=after
        )
    items, next_cursor = page(rows, limit, lambda r: (r["created_at"].isoformat(), r["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.post("/inbox-items/{item_id}/close", response_model=InboxItemOut)
async def close_inbox_item(item_id: UUID, payload: CloseIn, ctx: Staff) -> Any:
    """Close an open item (409 `invalid_transition` if already closed)."""
    async with ctx.transaction() as conn:
        return await inbox.close_item(
            conn, item_id, payload.note, ctx.principal.actor, ctx.clock.now()
        )
