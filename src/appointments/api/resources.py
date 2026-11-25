"""Resources (SPEC 10.2 Admin; GET also staff)."""

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from appointments.api.crud import Admin, AdminOrStaff, merge, paged, partial
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import Resource as ResourceRow
from appointments.domain.policies import PositiveInt
from appointments.services import catalogue, crud

router = APIRouter(prefix="/v1", tags=["admin"])


class ResourceFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["person", "asset"]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    capacity: PositiveInt = 1
    seats: PositiveInt | None = None
    room_type: Annotated[str, Field(min_length=1, max_length=100)] | None = None
    default_location_id: UUID | None = None
    active: bool = True


class Resource(ResourceFields):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    created_at: datetime


if TYPE_CHECKING:
    ResourcePatch = BaseModel
else:
    ResourcePatch = partial(ResourceFields)


@router.get("/resources", response_model=Page[Resource])
async def list_resources(ctx: AdminOrStaff, limit: Limit = 50, cursor: Cursor = None) -> Any:
    after = decode_cursor(cursor, (str, UUID))
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, ResourceRow, ("name", "id"), limit + 1, after)
    return paged(rows, limit, lambda r: (r["name"], r["id"]))


@router.post("/resources", response_model=Resource, status_code=201)
async def create_resource(payload: ResourceFields, ctx: Admin) -> Any:
    now = ctx.clock.now()
    values = payload.model_dump() | {
        "company_id": ctx.company_id,
        "created_at": now,
        "updated_at": now,
    }
    async with ctx.transaction() as conn:
        return await crud.create(conn, ResourceRow, values)


@router.get("/resources/{resource_id}", response_model=Resource)
async def get_resource(resource_id: UUID, ctx: AdminOrStaff) -> Any:
    async with ctx.transaction() as conn:
        return await crud.get(conn, ResourceRow, resource_id)


@router.patch("/resources/{resource_id}", response_model=Resource)
async def patch_resource(resource_id: UUID, patch: ResourcePatch, ctx: Admin) -> Any:
    """In `fixed` location mode a new default location moves the resource's schedule
    blocks with it (409 `location_conflict` if that double-books the location)."""
    async with ctx.transaction() as conn:
        current = await crud.get(conn, ResourceRow, resource_id)
        merged = merge(ResourceFields, current, patch)
        return await catalogue.update_resource(
            conn, resource_id, current, merged.model_dump(), ctx.clock.now()
        )


@router.delete("/resources/{resource_id}", status_code=204)
async def deactivate_resource(resource_id: UUID, ctx: Admin) -> Response:
    """Deactivates; appointments and schedules keep referring to the resource."""
    async with ctx.transaction() as conn:
        await crud.change(
            conn, ResourceRow, resource_id, {"active": False, "updated_at": ctx.clock.now()}
        )
    return Response(status_code=204)
