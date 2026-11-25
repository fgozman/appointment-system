from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.crud import Admin, CatalogueReader, paged
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.db.models import ServiceCategory as CategoryRow
from appointments.domain.policies import INT32_MAX
from appointments.services import catalogue, crud

router = APIRouter(prefix="/v1", tags=["admin"])

Name = Annotated[str, Field(min_length=1, max_length=200)]
SortOrder = Annotated[int, Field(ge=-INT32_MAX, le=INT32_MAX)]


class ServiceCategory(BaseModel):
    id: UUID
    name: str
    sort_order: int


class ServiceCategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    sort_order: SortOrder = 0


class ServiceCategoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name | SkipJsonSchema[None] = None
    sort_order: SortOrder | SkipJsonSchema[None] = None


@router.get("/service-categories", response_model=Page[ServiceCategory])
async def list_service_categories(
    ctx: CatalogueReader, limit: Limit = 50, cursor: Cursor = None
) -> Any:
    after = decode_cursor(cursor, (int, UUID))
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, CategoryRow, ("sort_order", "id"), limit + 1, after)
    return paged(rows, limit, lambda r: (r["sort_order"], r["id"]))


@router.post("/service-categories", response_model=ServiceCategory, status_code=201)
async def create_service_category(
    payload: ServiceCategoryCreate,
    request: Request,
    ctx: Admin,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    async def create(conn: AsyncConnection) -> dict[str, Any]:
        row = await catalogue.create_service_category(
            conn, ctx.company_id, payload.name, payload.sort_order, ctx.clock.now()
        )
        return ServiceCategory.model_validate(row).model_dump(mode="json")

    return await create_once(ctx, request, idempotency_key, payload, create)


@router.patch("/service-categories/{category_id}", response_model=ServiceCategory)
async def patch_service_category(category_id: UUID, patch: ServiceCategoryPatch, ctx: Admin) -> Any:
    changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
    async with ctx.transaction() as conn:
        return await crud.change(
            conn, CategoryRow, category_id, changes | {"updated_at": ctx.clock.now()}
        )


@router.delete("/service-categories/{category_id}", status_code=204)
async def delete_service_category(category_id: UUID, ctx: Admin) -> Response:
    """Its services stay, without a category."""
    async with ctx.transaction() as conn:
        await catalogue.delete_service_category(conn, category_id)
    return Response(status_code=204)
