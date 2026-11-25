from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.services import catalogue

router = APIRouter(prefix="/v1", tags=["admin"])


class Resource(BaseModel):
    id: UUID
    kind: str
    name: str
    capacity: int
    seats: int | None
    room_type: str | None
    default_location_id: UUID | None
    active: bool


@router.get("/resources", response_model=Page[Resource])
async def list_resources(
    ctx: Annotated[TenantContext, Depends(tenant("admin", "staff"))],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> Any:
    after = decode_cursor(cursor, (str, UUID))
    async with ctx.transaction() as conn:
        rows = await catalogue.list_resources(conn, limit + 1, after)
    items, next_cursor = page(rows, limit, lambda r: (r["name"], r["id"]))
    return {"items": items, "next_cursor": next_cursor}
