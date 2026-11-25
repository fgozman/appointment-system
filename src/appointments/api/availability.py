"""Availability (SPEC 10.2 Booking; scopes `booking`, `conversation`): BR-01..BR-06, BR-17."""

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from appointments.api.dependencies import TenantContext, tenant
from appointments.domain.slots import NoneReason, PartOfDay
from appointments.services import availability
from appointments.services.availability import Context

router = APIRouter(prefix="/v1", tags=["booking"])

Booking = Annotated[TenantContext, Depends(tenant("booking", "conversation"))]


class SlotQuery(BaseModel):
    """`from`/`to` bound the slot start (`[from, to)`, RFC 3339 with offset); they default
    to the booking window. `limit` defaults to the company's `slots_shown`.
    `part_of_day` (company time): morning < 12:00 <= afternoon < 17:00 <= evening."""

    model_config = ConfigDict(populate_by_name=True)

    service_id: UUID
    resource_id: list[UUID] = Field(default_factory=list, max_length=100)
    from_: AwareDatetime | None = Field(default=None, alias="from")
    to: AwareDatetime | None = None
    part_of_day: PartOfDay | None = None
    party_size: Annotated[int, Field(ge=1, le=1000)] | None = None
    limit: Annotated[int, Field(ge=1, le=200)] | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.from_ is not None and self.to is not None and self.from_ >= self.to:
            raise ValueError("from must be before to")
        return self


class StayQuery(BaseModel):
    service_id: UUID
    check_in: date
    check_out: date
    guests: Annotated[int, Field(ge=1, le=1000)] = 1

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.check_out <= self.check_in:
            raise ValueError("check_out must be after check_in (at least one night)")
        return self


class Fee(BaseModel):
    amount: Decimal
    currency: str
    kind: Literal["price", "deposit", "no_show_fee"]


class Slot(BaseModel):
    start: datetime
    end: datetime
    resource_id: UUID
    resource_name: str
    location_id: UUID | None


class AvailabilityOut(BaseModel):
    """Slots nearest first, times in the company time zone; `none_reason` explains an
    empty list."""

    service_id: UUID
    time_zone: str
    fee: Fee | None
    slots: list[Slot]
    none_reason: NoneReason | None


class Room(BaseModel):
    resource_id: UUID
    name: str
    room_type: str | None
    seats: int | None


class StayOut(BaseModel):
    """Rooms free for every night of the stay, ordered by name."""

    service_id: UUID
    time_zone: str
    fee: Fee | None
    check_in_at: datetime
    check_out_at: datetime
    nights: int
    rooms: list[Room]
    none_reason: NoneReason | None


def _common(ctx: Context) -> dict[str, Any]:
    return {
        "service_id": ctx.service["id"],
        "time_zone": ctx.time_zone.key,
        "fee": ctx.fee and vars(ctx.fee),
    }


@router.get("/availability", response_model=AvailabilityOut)
async def get_availability(query: Annotated[SlotQuery, Query()], ctx: Booking) -> Any:
    async with ctx.transaction() as conn:
        found = await availability.interval_availability(
            conn,
            service_id=query.service_id,
            resource_ids=query.resource_id,
            window_from=query.from_,
            window_to=query.to,
            part_of_day=query.part_of_day,
            party_size=query.party_size,
            limit=query.limit,
            now=ctx.clock.now(),
        )
    tz = found.context.time_zone
    return _common(found.context) | {
        "slots": [
            vars(s) | {"start": s.start.astimezone(tz), "end": s.end.astimezone(tz)}
            for s in found.result.slots
        ],
        "none_reason": found.result.none_reason,
    }


@router.get("/stay-availability", response_model=StayOut)
async def get_stay_availability(query: Annotated[StayQuery, Query()], ctx: Booking) -> Any:
    """422 `stay_rule_violation` with `violations: [{room_type, rule}]` when the stay rules
    rule out every room type that could host the guests."""
    async with ctx.transaction() as conn:
        found = await availability.stay_availability(
            conn,
            service_id=query.service_id,
            check_in=query.check_in,
            check_out=query.check_out,
            guests=query.guests,
            now=ctx.clock.now(),
        )
    tz, result = found.context.time_zone, found.result
    return _common(found.context) | {
        "check_in_at": result.check_in_at.astimezone(tz),
        "check_out_at": result.check_out_at.astimezone(tz),
        "nights": result.nights,
        "rooms": [vars(r) for r in result.rooms],
        "none_reason": result.none_reason,
    }
