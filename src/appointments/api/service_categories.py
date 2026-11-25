from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.domain.policies import INT32_MAX
from appointments.services import catalogue

router = APIRouter(prefix="/v1", tags=["admin"])


class ServiceCategory(BaseModel):
    id: UUID
    name: str
    sort_order: int


class ServiceCategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    sort_order: int = Field(default=0, ge=-INT32_MAX, le=INT32_MAX)


@router.get("/service-categories", response_model=Page[ServiceCategory])
async def list_service_categories(
    ctx: Annotated[TenantContext, Depends(tenant("admin", "booking", "conversation"))],
    limit: Limit = 50,
    cursor: Cursor = None,
) -> Any:
    after = decode_cursor(cursor, (int, UUID))
    async with ctx.transaction() as conn:
        rows = await catalogue.list_service_categories(conn, limit + 1, after)
    items, next_cursor = page(rows, limit, lambda r: (r["sort_order"], r["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.post("/service-categories", response_model=ServiceCategory, status_code=201)
async def create_service_category(
    payload: ServiceCategoryCreate,
    request: Request,
    ctx: Annotated[TenantContext, Depends(tenant("admin"))],
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    async def create(conn: Any) -> dict[str, Any]:
        row = await catalogue.create_service_category(
            conn, ctx.company_id, payload.name, payload.sort_order, ctx.clock.now()
        )
        return ServiceCategory.model_validate(row).model_dump(mode="json")

    return await create_once(ctx, request, idempotency_key, payload, create)
