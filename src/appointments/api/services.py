"""Services (SPEC 10.2 Admin; GET also booking, conversation)."""

from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import ColumnElement

from appointments.api.crud import Admin, CatalogueReader, merge, paged, partial
from appointments.api.pagination import Cursor, Limit, Page, decode_cursor
from appointments.api.resources import Resource
from appointments.api.schemas import WallTime
from appointments.db.models import Service as ServiceRow
from appointments.domain.policies import (
    DeadlinePolicy,
    NonNegativeInt,
    NoShowPolicy,
    PositiveInt,
    ReminderOffsets,
    WaitlistPolicy,
)
from appointments.services import catalogue, crud

router = APIRouter(prefix="/v1", tags=["admin"])

SlotType = Literal["interval", "night_range"]
FeeKind = Literal["price", "deposit", "no_show_fee"]


class RequiredField(BaseModel):
    """A booking field the client must provide; `sensitive` values never reach a model."""

    model_config = ConfigDict(extra="forbid")

    key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
    label: Annotated[str, Field(min_length=1, max_length=200)]
    type: Literal["text", "number", "date", "phone", "email"]
    sensitive: bool = False


def _unique_keys(fields: list[RequiredField]) -> list[RequiredField]:
    if len({f.key for f in fields}) != len(fields):
        raise ValueError("required field keys must be unique")
    return fields


class ServiceFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category_id: UUID | None = None
    name: Annotated[str, Field(min_length=1, max_length=200)]
    slot_type: SlotType
    duration_minutes: PositiveInt | None = None
    buffer_minutes: NonNegativeInt = 0
    check_in_time: WallTime | None = None
    check_out_time: WallTime | None = None
    fee_amount: Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)] | None = None
    fee_currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    fee_kind: FeeKind | None = None
    required_fields: Annotated[list[RequiredField], AfterValidator(_unique_keys)] = []
    sensitive: bool = False
    active: bool = True
    # Policy overrides (SPEC 7 fields marked "service"); null = company default.
    hold_minutes: PositiveInt | None = None
    min_lead_minutes: NonNegativeInt | None = None
    max_horizon_days: PositiveInt | None = None
    reminder_offsets_minutes: ReminderOffsets | None = None
    confirmation_deadline_minutes: NonNegativeInt | None = None
    deadline_policy: DeadlinePolicy | None = None
    cancellation_cutoff_minutes: NonNegativeInt | None = None
    max_active_per_client_service: PositiveInt | None = None
    no_show_policy: NoShowPolicy | None = None
    waitlist_policy: WaitlistPolicy | None = None

    @model_validator(mode="after")
    def _slot_and_fee_rules(self) -> Self:
        if self.slot_type == "interval" and self.duration_minutes is None:
            raise ValueError("interval services need duration_minutes")
        if self.slot_type == "night_range" and (
            self.check_in_time is None or self.check_out_time is None
        ):
            raise ValueError("night_range services need check_in_time and check_out_time")
        fee = (self.fee_amount, self.fee_currency, self.fee_kind)
        if any(v is None for v in fee) and any(v is not None for v in fee):
            raise ValueError("fee_amount, fee_currency and fee_kind go together")
        return self

    def to_row(self) -> dict[str, Any]:
        return self.model_dump(mode="python", exclude_none=False) | {
            "required_fields": [f.model_dump() for f in self.required_fields],
            "no_show_policy": self.no_show_policy
            and self.no_show_policy.model_dump(exclude_none=True),
            "waitlist_policy": self.waitlist_policy and self.waitlist_policy.model_dump(),
        }


class Service(ServiceFields):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def _slot_and_fee_rules(self) -> Self:  # stored rows are already valid
        return self


if TYPE_CHECKING:
    ServicePatch = BaseModel
else:
    ServicePatch = partial(ServiceFields)


class ServiceResources(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resource_ids: Annotated[list[UUID], Field(max_length=500)]


class ResourceList(BaseModel):
    items: list[Resource]


@router.get("/services", response_model=Page[Service])
async def list_services(
    ctx: CatalogueReader,
    active: bool | None = None,
    category_id: UUID | None = None,
    limit: Limit = 50,
    cursor: Cursor = None,
) -> Any:
    after = decode_cursor(cursor, (str, UUID))
    filters: list[ColumnElement[bool]] = []
    if active is not None:
        filters.append(ServiceRow.active.is_(active))
    if category_id is not None:
        filters.append(ServiceRow.category_id == category_id)
    async with ctx.transaction() as conn:
        rows = await crud.page(conn, ServiceRow, ("name", "id"), limit + 1, after, *filters)
    return paged(rows, limit, lambda r: (r["name"], r["id"]))


@router.post("/services", response_model=Service, status_code=201)
async def create_service(payload: ServiceFields, ctx: Admin) -> Any:
    now = ctx.clock.now()
    values = payload.to_row() | {"company_id": ctx.company_id, "created_at": now, "updated_at": now}
    async with ctx.transaction() as conn:
        return await crud.create(conn, ServiceRow, values)


@router.get("/services/{service_id}", response_model=Service)
async def get_service(service_id: UUID, ctx: CatalogueReader) -> Any:
    async with ctx.transaction() as conn:
        return await crud.get(conn, ServiceRow, service_id)


@router.patch("/services/{service_id}", response_model=Service)
async def patch_service(service_id: UUID, patch: ServicePatch, ctx: Admin) -> Any:
    """Fields left out stay; policy overrides set to null fall back to the company default."""
    async with ctx.transaction() as conn:
        current = await crud.get(conn, ServiceRow, service_id)
        merged = merge(ServiceFields, current, patch)
        return await crud.change(
            conn, ServiceRow, service_id, merged.to_row() | {"updated_at": ctx.clock.now()}
        )


@router.delete("/services/{service_id}", status_code=204)
async def deactivate_service(service_id: UUID, ctx: Admin) -> Response:
    """Deactivates; existing appointments keep their service."""
    async with ctx.transaction() as conn:
        await crud.change(
            conn, ServiceRow, service_id, {"active": False, "updated_at": ctx.clock.now()}
        )
    return Response(status_code=204)


@router.get("/services/{service_id}/resources", response_model=ResourceList)
async def service_resources(service_id: UUID, ctx: CatalogueReader) -> Any:
    async with ctx.transaction() as conn:
        await crud.get(conn, ServiceRow, service_id)
        return {"items": await catalogue.resources_of_service(conn, service_id)}


@router.put("/services/{service_id}/resources", response_model=ResourceList)
async def set_service_resources(service_id: UUID, payload: ServiceResources, ctx: Admin) -> Any:
    """Replace the set of resources delivering the service."""
    async with ctx.transaction() as conn:
        await crud.get(conn, ServiceRow, service_id)
        await catalogue.set_service_resources(
            conn, ctx.company_id, service_id, list(dict.fromkeys(payload.resource_ids))
        )
        return {"items": await catalogue.resources_of_service(conn, service_id)}
