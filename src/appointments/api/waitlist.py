"""Waitlist (SPEC 10.2 Booking; scopes `booking`, `conversation`): Flow D, BR-16."""

import re
from datetime import datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.api.appointments import (
    Appointment,
    BookingValue,
    ClientOrStaff,
    appointment_body,
)
from appointments.api.client_access import ClientTokenHeader, resolve_caller
from appointments.api.dependencies import TenantContext
from appointments.api.holds import Booking, ClientIn
from appointments.api.idempotency import IdempotencyKey, create_once
from appointments.db.tenancy import Actor, apply_tenant_context
from appointments.domain.policies import unique
from appointments.services import company_settings, waitlist

router = APIRouter(prefix="/v1", tags=["waitlist"])

_HHMM = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
Channel = Literal["whatsapp", "sms", "email"]


def _minutes(value: str) -> int:
    return 24 * 60 if value == "24:00" else int(value[:2]) * 60 + int(value[3:])


class PreferredTime(BaseModel):
    """Company wall time `[start, end)` (`end` may be `24:00`) on `weekdays` (1 = Monday;
    null = every day)."""

    model_config = ConfigDict(extra="forbid")

    weekdays: Annotated[list[Annotated[int, Field(ge=1, le=7)]], AfterValidator(unique)] | None = (
        None
    )
    start: str = Field(pattern=_HHMM.pattern, examples=["09:00"])
    end: str = Field(pattern=r"^(([01][0-9]|2[0-3]):[0-5][0-9]|24:00)$", examples=["12:00"])

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if _minutes(self.start) >= _minutes(self.end):
            raise ValueError("start must be before end")
        return self


class WaitlistEntryCreate(BaseModel):
    """Offers come for freed slots of the service starting in `[from, to)`, at the
    preferred times, on `resource_id` if given (else any resource of the service). The
    entry stays active until `to`."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    service_id: UUID
    resource_id: UUID | None = None
    wanted_from: AwareDatetime = Field(alias="from")
    wanted_to: AwareDatetime = Field(alias="to")
    preferred_times: Annotated[list[PreferredTime], Field(max_length=20)] = Field(
        default_factory=list
    )
    party_size: Annotated[int, Field(ge=1, le=1000)] | None = None
    booking_data: Annotated[dict[str, BookingValue], Field(max_length=50)] = Field(
        default_factory=dict, description="Values for the service's `required_fields`, by key"
    )
    client: ClientIn
    preferred_channel: Channel | None = Field(default=None, description="Stored on the client")
    consents: Annotated[list[Channel], AfterValidator(unique)] = Field(
        default_factory=list,
        description="Channels the client consents to be messaged on (BR-12); recorded "
        "with source `api`",
    )

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.wanted_from >= self.wanted_to:
            raise ValueError("from must be before to")
        return self


class WaitlistEntry(BaseModel):
    """Times in the company time zone."""

    model_config = ConfigDict(populate_by_name=True)

    id: UUID
    status: Literal["waiting", "offered", "fulfilled", "withdrawn", "expired"]
    service_id: UUID
    resource_id: UUID | None
    client_id: UUID
    wanted_from: datetime = Field(alias="from")
    wanted_to: datetime = Field(alias="to")
    preferred_times: list[PreferredTime]
    party_size: int | None
    booking_data: dict[str, Any]
    joined_at: datetime
    expires_at: datetime
    fulfilled_appointment_id: UUID | None
    time_zone: str


def entry_body(found: waitlist.Entry) -> dict[str, Any]:
    row, tz = found.row, found.time_zone
    return WaitlistEntry(
        id=row["id"],
        status=row["status"],
        service_id=row["service_id"],
        resource_id=row["resource_id"],
        client_id=row["client_id"],
        wanted_from=row["wanted"].lower.astimezone(tz),
        wanted_to=row["wanted"].upper.astimezone(tz),
        preferred_times=[PreferredTime(**p) for p in row["preferred_times"]],
        party_size=row["party_size"],
        booking_data=row["booking_data"],
        joined_at=row["joined_at"].astimezone(tz),
        expires_at=row["expires_at"].astimezone(tz),
        fulfilled_appointment_id=row["fulfilled_appointment_id"],
        time_zone=tz.key,
    ).model_dump(mode="json", by_alias=True)


@router.post("/waitlist-entries", response_model=WaitlistEntry, status_code=201)
async def join_waitlist(
    payload: WaitlistEntryCreate,
    request: Request,
    ctx: Booking,
    idempotency_key: IdempotencyKey = None,
) -> JSONResponse:
    """Join (BR-16): 422 `outside_schedule`, `missing_fields`, `client_restricted`,
    `waitlist_limit`; the client is told (`waitlist_joined`)."""
    join = waitlist.JoinRequest(
        service_id=payload.service_id,
        resource_id=payload.resource_id,
        wanted_from=payload.wanted_from,
        wanted_to=payload.wanted_to,
        contact=payload.client.contact,
        client_name=payload.client.name,
        preferred_times=[p.model_dump() for p in payload.preferred_times],
        party_size=payload.party_size,
        booking_data=payload.booking_data,
        preferred_channel=payload.preferred_channel,
        consents=tuple(payload.consents),
    )

    async def create(conn: AsyncConnection) -> dict[str, Any]:
        found = await waitlist.join(
            conn, ctx.company_id, join, ctx.clock.now(), ctx.services.notices
        )
        return entry_body(found)

    return await create_once(ctx, request, idempotency_key, payload, create)


@router.get("/waitlist-entries/{entry_id}", response_model=WaitlistEntry)
async def get_waitlist_entry(
    entry_id: UUID, ctx: ClientOrStaff, client_token: ClientTokenHeader = None
) -> Any:
    """Client token (the entry's client) or `staff` scope."""
    async with ctx.transaction() as conn:
        caller = await resolve_caller(conn, ctx, client_token)
        found = await waitlist.get_entry(conn, entry_id, caller.client_id)
    return entry_body(found)


@router.delete("/waitlist-entries/{entry_id}", status_code=204)
async def leave_waitlist(
    entry_id: UUID, ctx: ClientOrStaff, client_token: ClientTokenHeader = None
) -> Response:
    """The entry becomes `withdrawn` (repeating it is a no-op); an open offer of the entry
    is declined and the next entries are offered the slot."""
    async with ctx.transaction() as conn:
        caller = await resolve_caller(conn, ctx, client_token)
        await waitlist.withdraw(
            conn, entry_id, caller.client_id, ctx.clock.now(), ctx.services.notices
        )
    return Response(status_code=204)


class WaitlistOffer(BaseModel):
    """An offered slot (times in the company time zone)."""

    id: UUID
    entry_id: UUID
    status: Literal["open", "accepted", "declined", "expired", "taken"]
    resource_id: UUID
    start: datetime
    end: datetime
    offered_at: datetime
    expires_at: datetime
    responded_at: datetime | None
    time_zone: str


def offer_body(row: dict[str, Any], tz: ZoneInfo) -> dict[str, Any]:
    return WaitlistOffer(
        id=row["id"],
        entry_id=row["entry_id"],
        status=row["status"],
        resource_id=row["resource_id"],
        start=row["period"].lower.astimezone(tz),
        end=row["period"].upper.astimezone(tz),
        offered_at=row["offered_at"].astimezone(tz),
        expires_at=row["expires_at"].astimezone(tz),
        responded_at=row["responded_at"] and row["responded_at"].astimezone(tz),
        time_zone=tz.key,
    ).model_dump(mode="json")


async def _as_offer_client(conn: AsyncConnection, ctx: TenantContext, offer_id: UUID) -> None:
    """The offer's client is the actor (audit trail); the offer id is unguessable and was
    sent only to them, like a hold id (no client token)."""
    client_id = await waitlist.offer_client(conn, offer_id)
    await apply_tenant_context(conn, ctx.company_id, Actor("client", str(client_id), "api"))


@router.post("/waitlist-offers/{offer_id}/accept", response_model=Appointment)
async def accept_offer(offer_id: UUID, ctx: Booking) -> Any:
    """The slot becomes the client's `booked` appointment (as a commit: reminders,
    `booking_confirmed`); other open offers of the slot become `taken`. 409 `offer_taken`,
    `offer_expired`, `invalid_transition`; 422 as for `POST /v1/appointments`."""
    async with ctx.transaction() as conn:
        await _as_offer_client(conn, ctx, offer_id)
        found = await waitlist.accept(
            conn, offer_id, ctx.clock.now(), ctx.services.notices, ctx.services.random
        )
    return appointment_body(found)


@router.post("/waitlist-offers/{offer_id}/decline", response_model=WaitlistOffer)
async def decline_offer(offer_id: UUID, ctx: Booking) -> Any:
    """The entry waits again and the next entries are offered the slot; declining twice
    is a no-op. 409 `offer_taken`, `offer_expired`, `invalid_transition`."""
    async with ctx.transaction() as conn:
        await _as_offer_client(conn, ctx, offer_id)
        declined = await waitlist.decline(conn, offer_id, ctx.clock.now(), ctx.services.notices)
        tz = ZoneInfo((await company_settings.get_settings(conn))["time_zone"])
    return offer_body(declined, tz)
