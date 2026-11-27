"""Appointments (SPEC 10.2 Booking; scopes `booking`, `conversation`): commit a hold."""

import re
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.availability import Fee
from appointments.api.client_access import ClientTokenHeader, resolve_caller
from appointments.api.dependencies import TenantContext, tenant
from appointments.api.holds import Booking
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.api.transactions import in_transaction
from appointments.domain.policies import unique
from appointments.errors import AppError
from appointments.services import booking

router = APIRouter(prefix="/v1", tags=["booking"])

ClientOrStaff = Annotated[TenantContext, Depends(tenant("booking", "conversation", "staff"))]

ClientOnly = Annotated[TenantContext, Depends(tenant("booking", "conversation"))]
IfMatch = Annotated[
    str | None,
    Header(alias="If-Match", description="The appointment `version`, optionally quoted"),
]
_VERSION = re.compile(r'^"?([0-9]{1,9})"?$')


def expected_version(if_match: str | None) -> int | None:
    if if_match is None:
        return None
    found = _VERSION.match(if_match.strip())
    if found is None:
        raise AppError(422, "invalid_request", "If-Match must be the appointment version")
    return int(found.group(1))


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
    consents: Annotated[list[Literal["whatsapp", "sms", "email"]], AfterValidator(unique)] = Field(
        default_factory=list,
        description="Channels the client consents to be messaged on (BR-12); recorded "
        "with source `api`",
    )


class Reschedule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hold_id: UUID = Field(description="A hold of the same client and service")


class Paid(BaseModel):
    amount: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    currency: str = Field(pattern="^[A-Z]{3}$", description="ISO 4217")


class Appointment(BaseModel):
    """Times in the company time zone; `fee` is the snapshot taken at booking (BR-14);
    `paid` and `payment_reference` are what staff recorded. An excused no-show
    (`outcome_excused_at`) no longer counts towards restrictions (BR-15)."""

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
    paid: Paid | None
    payment_reference: str | None
    booked_at: datetime | None
    confirmed_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: Literal["client_request", "staff_request", "auto_deadline", "rescheduled"] | None
    rescheduled_from_id: UUID | None
    outcome_marked_at: datetime | None
    outcome_excused_at: datetime | None
    version: int


def appointment_body(found: booking.Booked) -> dict[str, Any]:
    return appointment_out(found.appointment, found.context.time_zone)


def appointment_out(row: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    def local(moment: datetime | None) -> datetime | None:
        return moment and moment.astimezone(tz)

    fee = None
    if row["fee_amount"] is not None:
        fee = Fee(amount=row["fee_amount"], currency=row["fee_currency"], kind=row["fee_kind"])
    paid = None
    if row["paid_amount"] is not None:
        paid = Paid(amount=row["paid_amount"], currency=row["paid_currency"])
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
        paid=paid,
        payment_reference=row["payment_reference"],
        booked_at=local(row["booked_at"]),
        confirmed_at=local(row["confirmed_at"]),
        cancelled_at=local(row["cancelled_at"]),
        cancel_reason=row["cancel_reason"],
        rescheduled_from_id=row["rescheduled_from_id"],
        outcome_marked_at=local(row["outcome_marked_at"]),
        outcome_excused_at=local(row["outcome_excused_at"]),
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
    commit = booking.CommitRequest(
        payload.hold_id,
        payload.booking_data,
        payload.preferred_channel,
        tuple(payload.consents),
    )

    async def create(conn: AsyncConnection) -> dict[str, Any]:
        found = await booking.commit(conn, commit, ctx.clock.now(), ctx.services.notices)
        return appointment_body(found)

    return await create_once(ctx, request, idempotency_key, payload, create)


@router.get("/appointments/by-reference/{reference_code}", response_model=Appointment)
async def get_appointment_by_reference(
    reference_code: str, ctx: ClientOrStaff, client_token: ClientTokenHeader = None
) -> Any:
    """Client token (the appointment's client) or `staff` scope."""
    async with ctx.transaction() as conn:
        caller = await resolve_caller(conn, ctx, client_token)
        found = await booking.get(conn, caller.client_id, reference_code=reference_code)
    return appointment_body(found)


@router.get("/appointments/{appointment_id}", response_model=Appointment)
async def get_appointment(
    appointment_id: UUID, ctx: ClientOrStaff, client_token: ClientTokenHeader = None
) -> Any:
    """Client token (the appointment's client) or `staff` scope."""
    async with ctx.transaction() as conn:
        caller = await resolve_caller(conn, ctx, client_token)
        found = await booking.get(conn, caller.client_id, appointment_id=appointment_id)
    return appointment_body(found)


@router.post("/appointments/{appointment_id}/confirm", response_model=Appointment)
async def confirm_appointment(
    appointment_id: UUID,
    ctx: ClientOnly,
    client_token: ClientTokenHeader = None,
    if_match: IfMatch = None,
) -> Any:
    """Confirm attendance: `booked` → `confirmed`; 409 `invalid_transition`; 412
    `version_mismatch` for a stale `If-Match`."""
    version = expected_version(if_match)
    async with ctx.transaction() as conn:
        caller = await resolve_caller(conn, ctx, client_token)
        found = await booking.confirm(
            conn, appointment_id, caller.client_id, version, ctx.clock.now()
        )
    return appointment_body(found)


@router.post("/appointments/{appointment_id}/cancel", response_model=Appointment)
async def cancel_appointment(
    appointment_id: UUID,
    ctx: ClientOrStaff,
    client_token: ClientTokenHeader = None,
    if_match: IfMatch = None,
) -> Any:
    """Clients until `cancellation_cutoff_minutes` before start (else 422 `past_cutoff` and
    an inbox item for staff); `staff` scope at any time."""
    version = expected_version(if_match)

    async def cancel(conn: AsyncConnection) -> booking.Booked:
        caller = await resolve_caller(conn, ctx, client_token)
        return await booking.cancel(
            conn,
            appointment_id,
            caller.client_id,
            version,
            ctx.clock.now(),
            ctx.services.waitlist,
            ctx.services.notices,
        )

    return appointment_body(await in_transaction(ctx, cancel))


@router.post("/appointments/{appointment_id}/reschedule", response_model=Appointment)
async def reschedule_appointment(
    appointment_id: UUID,
    payload: Reschedule,
    ctx: ClientOrStaff,
    client_token: ClientTokenHeader = None,
    if_match: IfMatch = None,
) -> Any:
    """Returns the new appointment; the old one is cancelled (`rescheduled`) in the same
    transaction. Clients are held to the cutoff (422 `past_cutoff`); 409 `hold_expired`."""
    version = expected_version(if_match)

    async def reschedule(conn: AsyncConnection) -> booking.Booked:
        caller = await resolve_caller(conn, ctx, client_token)
        return await booking.reschedule(
            conn,
            appointment_id,
            caller.client_id,
            version,
            payload.hold_id,
            ctx.clock.now(),
            ctx.services.waitlist,
            ctx.services.notices,
        )

    return appointment_body(await in_transaction(ctx, reschedule))
