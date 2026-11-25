"""Holds (SPEC 10.2 Booking; scopes `booking`, `conversation`): BR-03, BR-04."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.dependencies import TenantContext, tenant
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.domain.clients import ClientContact, InvalidClientContactError
from appointments.services import booking

router = APIRouter(prefix="/v1", tags=["booking"])

Booking = Annotated[TenantContext, Depends(tenant("booking", "conversation"))]


class ClientIn(BaseModel):
    """Found by phone, else by email, else created (BR-07: a phone or an email)."""

    model_config = ConfigDict(extra="forbid")

    phone: str | None = Field(default=None, max_length=16, description="E.164")
    email: str | None = Field(default=None, max_length=320)
    name: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _contact(self) -> Self:
        try:
            ClientContact.create(self.phone, self.email)
        except InvalidClientContactError as error:
            raise ValueError(str(error)) from None
        return self

    @property
    def contact(self) -> ClientContact:
        return ClientContact.create(self.phone, self.email)


class HoldCreate(BaseModel):
    """`start` must be a slot of `GET /v1/availability` for this resource (interval
    services only)."""

    model_config = ConfigDict(extra="forbid")

    service_id: UUID
    resource_id: UUID
    start: AwareDatetime
    party_size: Annotated[int, Field(ge=1, le=1000)] | None = None
    client: ClientIn


class Hold(BaseModel):
    id: UUID
    status: Literal["held", "booked", "expired"]
    service_id: UUID
    resource_id: UUID
    client_id: UUID
    start: datetime
    end: datetime
    hold_expires_at: datetime
    time_zone: str


def hold_body(found: booking.Booked) -> dict[str, Any]:
    row, tz = found.appointment, found.context.time_zone
    return Hold(
        id=row["id"],
        status=row["status"],
        service_id=row["service_id"],
        resource_id=row["resource_id"],
        client_id=row["client_id"],
        start=row["period"].lower.astimezone(tz),
        end=row["period"].upper.astimezone(tz),
        hold_expires_at=row["hold_expires_at"].astimezone(tz),
        time_zone=tz.key,
    ).model_dump(mode="json")


@router.post("/holds", response_model=Hold, status_code=201)
async def create_hold(
    payload: HoldCreate, request: Request, ctx: Booking, idempotency_key: IdempotencyKey = None
) -> JSONResponse:
    """Holds the slot for `hold_minutes` (BR-04)."""
    hold_request = booking.HoldRequest(
        service_id=payload.service_id,
        resource_id=payload.resource_id,
        start=payload.start,
        party_size=payload.party_size,
        contact=payload.client.contact,
        client_name=payload.client.name,
    )

    async def create(conn: AsyncConnection) -> dict[str, Any]:
        found = await booking.create_hold(
            conn, ctx.company_id, hold_request, ctx.clock.now(), ctx.services.random
        )
        return hold_body(found)

    return await create_once(ctx, request, idempotency_key, payload, create)


@router.delete("/holds/{hold_id}", status_code=204)
async def release_hold(hold_id: UUID, ctx: Booking) -> Response:
    """The hold becomes `expired` and its slot is free again; releasing twice is a no-op;
    a booked appointment → 409 `invalid_transition`."""
    async with ctx.transaction() as conn:
        await booking.release_hold(conn, hold_id, ctx.clock.now(), ctx.services.waitlist)
    return Response(status_code=204)
