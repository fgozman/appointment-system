"""Platform API (SPEC 10.2): platform admin tokens only; runs as `app_platform`."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import SkipJsonSchema

from appointments.api.dependencies import PlatformDep
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor, page
from appointments.api.schemas import CompanyUserOut
from appointments.api.security_events import SecurityEventFilters, SecurityEventOut, list_page
from appointments.domain.policies import Email, Language, TimeZone
from appointments.services import companies

router = APIRouter(prefix="/v1/platform", tags=["platform"])

Slug = Annotated[str, Field(pattern=r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$")]
Name = Annotated[str, Field(min_length=1, max_length=200)]


class PlatformCompany(BaseModel):
    id: UUID
    name: str
    slug: str
    status: Literal["active", "suspended"]
    time_zone: str
    default_language: str
    suspended_at: datetime | None
    suspended_reason: str | None
    idp_organization_id: str | None
    created_at: datetime
    updated_at: datetime


class CompanyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Name
    slug: Slug
    time_zone: TimeZone = "Europe/Bucharest"
    default_language: Language
    admin_email: Email


class CompanyPatch(BaseModel):
    """Name and status-independent details; the slug (IdP organization alias) is fixed."""

    model_config = ConfigDict(extra="forbid")

    name: Name | SkipJsonSchema[None] = None
    time_zone: TimeZone | SkipJsonSchema[None] = None
    default_language: Language | SkipJsonSchema[None] = None


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, Field(min_length=1, max_length=500)]


class Reactivation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Annotated[str, Field(max_length=500)] | None = None


class AdminInvite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email


@router.get("/companies", response_model=Page[PlatformCompany])
async def list_companies(ctx: PlatformDep, limit: Limit = 50, cursor: Cursor = None) -> Any:
    after = decode_cursor(cursor, (str, UUID))
    async with ctx.transaction() as conn:
        rows = await companies.list_all(conn, limit + 1, after)
    items, next_cursor = page(rows, limit, lambda r: (r["slug"], r["id"]))
    return {"items": items, "next_cursor": next_cursor}


@router.post("/companies", response_model=PlatformCompany, status_code=201)
async def create_company(payload: CompanyCreate, ctx: PlatformDep) -> Any:
    """Create the company, its IdP organization and the first admin's invitation."""
    async with ctx.transaction() as conn:
        return await companies.create(
            conn,
            ctx.services.identity_provider,
            ctx.principal,
            ctx.meta.source_ip,
            **payload.model_dump(),
            now=ctx.clock.now(),
        )


@router.get("/companies/{company_id}", response_model=PlatformCompany)
async def get_company(company_id: UUID, ctx: PlatformDep) -> Any:
    async with ctx.transaction() as conn:
        return await companies.get(conn, company_id)


@router.patch("/companies/{company_id}", response_model=PlatformCompany)
async def patch_company(company_id: UUID, patch: CompanyPatch, ctx: PlatformDep) -> Any:
    changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
    async with ctx.transaction() as conn:
        return await companies.update_details(conn, company_id, changes, ctx.clock.now())


@router.post("/companies/{company_id}/suspend", response_model=PlatformCompany)
async def suspend_company(company_id: UUID, payload: StatusChange, ctx: PlatformDep) -> Any:
    """Refuse the company's tokens and keys (within 60 s) and stop its messages (BR-20)."""
    async with ctx.transaction() as conn:
        return await companies.set_status(
            conn,
            ctx.principal,
            ctx.meta.source_ip,
            company_id,
            suspend=True,
            reason=payload.reason,
            now=ctx.clock.now(),
        )


@router.post("/companies/{company_id}/reactivate", response_model=PlatformCompany)
async def reactivate_company(company_id: UUID, payload: Reactivation, ctx: PlatformDep) -> Any:
    async with ctx.transaction() as conn:
        return await companies.set_status(
            conn,
            ctx.principal,
            ctx.meta.source_ip,
            company_id,
            suspend=False,
            reason=payload.reason,
            now=ctx.clock.now(),
        )


@router.post("/companies/{company_id}/admins", response_model=CompanyUserOut, status_code=201)
async def invite_company_admin(company_id: UUID, payload: AdminInvite, ctx: PlatformDep) -> Any:
    """Invite an additional or replacement `company_admin`."""
    async with ctx.transaction() as conn:
        return await companies.invite_admin(
            conn,
            ctx.services.identity_provider,
            ctx.principal,
            ctx.meta.source_ip,
            company_id,
            payload.email,
            ctx.clock.now(),
        )


@router.get("/security-events", response_model=Page[SecurityEventOut])
async def all_security_events(
    ctx: PlatformDep,
    filters: Annotated[SecurityEventFilters, Query()],
    company_id: UUID | None = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> Any:
    """Security events of every company (and platform-level ones)."""
    async with ctx.transaction() as conn:
        return await list_page(conn, filters, limit, cursor, company_id=company_id)
