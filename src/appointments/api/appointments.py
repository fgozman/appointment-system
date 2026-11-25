"""Appointments (SPEC 10.2 Booking; scopes `booking`, `conversation`): commit a hold."""

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.availability import Fee
from appointments.api.holds import Booking
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.services import booking

router = APIRouter(prefix="/v1", tags=["booking"])

BookingValue = str | int | float | bool | None


class AppointmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hold_id: UUID
    booking_data: Annotated[dict[str, BookingValue], Field(max_length=50)] = Field(
        default_factory=dict, description="Values for the service's `required_fields`, by key"
    )
    preferred_channel: Literal["whatsapp", "sms", "email"] | None = Field(
        default=None, description="Stored on the client"
    )


class Appointment(BaseModel):
    """Times in the company time zone; `fee` is the snapshot taken at booking (BR-14)."""

    id: UUID
    reference_code: str
    status: Literal["held", "booked", "confirmed", "cancelled", "expired", "completed", "no_show"]
    service_id: UUID
    resource_id: UUID
    client_id: UUID | None
    start: datetime
    end: datetime
    time_zone: str
    party_size: int | None
    booking_data: dict[str, Any]
    fee: Fee | None
    payment_status: Literal["unpaid", "partly_paid", "paid", "refunded"]
    booked_at: datetime | None
    confirmed_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: Literal["client_request", "staff_request", "auto_deadline", "rescheduled"] | None
    rescheduled_from_id: UUID | None
    version: int


def appointment_body(found: booking.Booked) -> dict[str, Any]:
    row, tz = found.appointment, found.context.time_zone

    def local(moment: datetime | None) -> datetime | None:
        return moment and moment.astimezone(tz)

    fee = None
    if row["fee_amount"] is not None:
        fee = Fee(amount=row["fee_amount"], currency=row["fee_currency"], kind=row["fee_kind"])
    return Appointment(
        id=row["id"],
        reference_code=row["reference_code"],
        status=row["status"],
        service_id=row["service_id"],
        resource_id=row["resource_id"],
        client_id=row["client_id"],
        start=row["period"].lower.astimezone(tz),
        end=row["period"].upper.astimezone(tz),
        time_zone=tz.key,
        party_size=row["party_size"],
        booking_data=row["booking_data"],
        fee=fee,
        payment_status=row["payment_status"],
        booked_at=local(row["booked_at"]),
        confirmed_at=local(row["confirmed_at"]),
        cancelled_at=local(row["cancelled_at"]),
        cancel_reason=row["cancel_reason"],
        rescheduled_from_id=row["rescheduled_from_id"],
        version=row["version"],
    ).model_dump(mode="json")


@router.post("/appointments", response_model=Appointment, status_code=201)
async def create_appointment(
    payload: AppointmentCreate,
    request: Request,
    ctx: Booking,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Commit a hold: 409 `hold_expired`, `slot_taken`, `invalid_transition`; 422
    `booking_window`, `client_limit`, `client_restricted`, `missing_fields`."""
    commit = booking.CommitRequest(payload.hold_id, payload.booking_data, payload.preferred_channel)

    async def create(conn: AsyncConnection) -> dict[str, Any]:
        return appointment_body(await booking.commit(conn, commit, ctx.clock.now()))

    return await create_once(ctx, request, idempotency_key, payload, create)
