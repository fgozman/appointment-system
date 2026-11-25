"""Locations such as cabinets (SPEC 10.2 Admin, BR-18)."""

from datetime import datetime
from typing import TYPE_CHECKING, Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from appointments.api.crud import Admin, AdminOrStaff, merge, paged, partial
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import Location as LocationRow
from appointments.errors import in_use
from appointments.services import crud

router = APIRouter(prefix="/v1", tags=["admin"])

IN_USE = {
    "resources_company_id_default_location_id_fkey": in_use("a resource uses this location"),
    "schedule_blocks_company_id_location_id_fkey": in_use("a schedule block uses this location"),
}


class LocationFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, Field(min_length=1, max_length=200)]
    address: Annotated[str, Field(max_length=500)] | None = None


class Location(LocationFields):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    created_at: datetime


if TYPE_CHECKING:
    LocationPatch = BaseModel
else:
    LocationPatch = partial(LocationFields)


@router.get("/locations", response_model=Page[Location])
async def list_locations(ctx: AdminOrStaff, limit: Limit = 50, cursor: Cursor = None) -> Any:
    after = decode_cursor(cursor, (str, UUID))
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, LocationRow, ("name", "id"), limit + 1, after)
    return paged(rows, limit, lambda r: (r["name"], r["id"]))


@router.post("/locations", response_model=Location, status_code=201)
async def create_location(payload: LocationFields, ctx: Admin) -> Any:
    now = ctx.clock.now()
    values = payload.model_dump() | {
        "company_id": ctx.company_id,
        "created_at": now,
        "updated_at": now,
    }
    async with ctx.transaction() as conn:
        return await crud.create(conn, LocationRow, values)


@router.patch("/locations/{location_id}", response_model=Location)
async def patch_location(location_id: UUID, patch: LocationPatch, ctx: Admin) -> Any:
    async with ctx.transaction() as conn:
        merged = merge(LocationFields, await crud.get(conn, LocationRow, location_id), patch)
        return await crud.change(
            conn, LocationRow, location_id, merged.model_dump() | {"updated_at": ctx.clock.now()}
        )


@router.delete("/locations/{location_id}", status_code=204)
async def delete_location(location_id: UUID, ctx: Admin) -> Response:
    """409 `in_use` while a resource or schedule block refers to it."""
    async with ctx.transaction() as conn:
        await crud.remove(conn, LocationRow, location_id, IN_USE)
    return Response(status_code=204)
