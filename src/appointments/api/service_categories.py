from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from appointments.api.dependencies import TenantContext, tenant
from appointments.services import catalogue

router = APIRouter(prefix="/v1", tags=["admin"])


class ServiceCategory(BaseModel):
    id: UUID
    name: str
    sort_order: int


class ServiceCategoryPage(BaseModel):
    items: list[ServiceCategory]


@router.get("/service-categories", response_model=ServiceCategoryPage)
async def list_service_categories(
    ctx: Annotated[TenantContext, Depends(tenant("admin", "booking", "conversation"))],
) -> Any:
    async with ctx.transaction() as conn:
        return {"items": await catalogue.list_service_categories(conn)}
