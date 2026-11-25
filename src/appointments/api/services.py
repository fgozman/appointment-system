from datetime import time
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.errors import ApiError
from appointments.services import catalogue

router = APIRouter(prefix="/v1", tags=["admin"])


class Service(BaseModel):
    id: UUID
    category_id: UUID | None
    name: str
    slot_type: str
    duration_minutes: int | None
    buffer_minutes: int
    check_in_time: time | None
    check_out_time: time | None
    fee_amount: Decimal | None
    fee_currency: str | None
    fee_kind: str | None
    required_fields: Any
    sensitive: bool
    active: bool


@router.get("/services/{service_id}", response_model=Service)
async def get_service(
    service_id: UUID,
    ctx: Annotated[TenantContext, Depends(tenant("admin", "booking", "conversation"))],
) -> Any:
    async with ctx.transaction() as conn:
        service = await catalogue.get_service(conn, service_id)
    if service is None:
        raise ApiError(404, "not_found")
    return service
