from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from appointments.api.dependencies import TenantContext, tenant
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


class ResourcePage(BaseModel):
    items: list[Resource]


@router.get("/resources", response_model=ResourcePage)
async def list_resources(ctx: Annotated[TenantContext, Depends(tenant("admin", "staff"))]) -> Any:
    async with ctx.transaction() as conn:
        return {"items": await catalogue.list_resources(conn)}
