from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from appointments.api.dependencies import TenantContext, tenant
from appointments.services import company_settings

router = APIRouter(prefix="/v1", tags=["admin"])


class CompanySettings(BaseModel):
    slots_shown: int


class CompanySettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slots_shown: int | None = None


@router.get("/company", response_model=CompanySettings)
async def get_company(ctx: Annotated[TenantContext, Depends(tenant("admin"))]) -> Any:
    async with ctx.transaction() as conn:
        return await company_settings.get_settings(conn)


@router.patch("/company", response_model=CompanySettings)
async def patch_company(
    patch: CompanySettingsPatch, ctx: Annotated[TenantContext, Depends(tenant("admin"))]
) -> Any:
    async with ctx.transaction() as conn:
        return await company_settings.update_settings(conn, patch.model_dump(exclude_unset=True))
