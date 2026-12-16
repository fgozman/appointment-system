"""Availability use cases (SPEC 10.2 Booking): load one service's resources, schedules,
exceptions and active appointments under RLS, then let `domain.slots` compute."""

import uuid
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, case, or_, select
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import (
    Appointment,
    Resource,
    ScheduleBlock,
    ScheduleException,
    Service,
    ServiceResource,
    StayRule,
    WaitlistOffer,
)
from appointments.domain import slots
from appointments.domain.policies import EffectivePolicy, effective_policy
from appointments.errors import AppError, not_found
from appointments.services import company_settings
from appointments.services.schedules import range_dates

ONE_DAY = timedelta(days=1)
ALL_SLOTS = 100_000


@dataclass(frozen=True)
class Fee:
    amount: Decimal
    currency: str
    kind: str


@dataclass(frozen=True)
class Context:
    service: dict[str, Any]
    policy: EffectivePolicy
    time_zone: ZoneInfo
    slots_shown: int

    @property
    def fee(self) -> Fee | None:
        s = self.service
        if s["fee_amount"] is None:
            return None
        return Fee(s["fee_amount"], s["fee_currency"], s["fee_kind"])


@dataclass(frozen=True)
class Availability:
    context: Context
    result: slots.SlotResult


@dataclass(frozen=True)
class StayAvailability:
    context: Context
    result: slots.StayResult


async def service_context(
    conn: AsyncConnection, service_id: uuid.UUID, require_active: bool = True
) -> Context:
    """The service with its effective policy; unknown (or, by default, inactive) → 404."""
    found = (await conn.execute(select(Service).where(Service.id == service_id))).mappings()
    row = found.one_or_none()
    if row is None or (require_active and not row["active"]):
        raise not_found()
    service = dict(row)
    company = await company_settings.get_settings(conn)
    return Context(
        service,
        effective_policy(company, service),
        ZoneInfo(company["time_zone"]),
        company["slots_shown"],
    )


async def _context(conn: AsyncConnection, service_id: uuid.UUID, slot_type: str) -> Context:
    """Inactive or unknown services are 404; the wrong slot type is 422."""
    ctx = await service_context(conn, service_id)
    if ctx.service["slot_type"] != slot_type:
        endpoint = "/v1/availability" if slot_type == "night_range" else "/v1/stay-availability"
        raise AppError(
            422,
            "invalid_request",
            f"{ctx.service['slot_type']} services are searched with {endpoint}",
        )
    return ctx


async def _resources(
    conn: AsyncConnection, service_id: uuid.UUID, only: Sequence[uuid.UUID] = ()
) -> list[dict[str, Any]]:
    """Active resources delivering the service, optionally limited to `only`."""
    query = (
        select(Resource.__table__)
        .join(ServiceResource, ServiceResource.resource_id == Resource.id)
        .where(ServiceResource.service_id == service_id, Resource.active.is_(True))
        .order_by(Resource.name, Resource.id)
    )
    if only:
        query = query.where(Resource.id.in_(only))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def service_resources(conn: AsyncConnection, service_id: uuid.UUID) -> list[dict[str, Any]]:
    """Active resources delivering the service, by name."""
    return await _resources(conn, service_id)


async def _exceptions(
    conn: AsyncConnection, ids: list[uuid.UUID], period: Range[datetime]
) -> list[dict[str, Any]]:
    """Exceptions of these resources or of the whole company overlapping `period`. The
    company is named explicitly: the worker's `app_jobs` role bypasses RLS."""
    query = select(ScheduleException.__table__).where(
        ScheduleException.company_id == company_settings.CURRENT_COMPANY,
        or_(ScheduleException.resource_id.in_(ids), ScheduleException.resource_id.is_(None)),
        ScheduleException.period.overlaps(period),
    )
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def _busy(
    conn: AsyncConnection, ids: list[uuid.UUID], period: Range[datetime]
) -> dict[uuid.UUID, list[slots.Busy]]:
    # A waitlist hold with open offers does not lapse on its own: the offer-timeout job
    # decides whether the next entries get the slot (Flow D 6), as `expire_holds` does.
    open_offers = (
        select(WaitlistOffer.id)
        .where(WaitlistOffer.hold_id == Appointment.id, WaitlistOffer.status == "open")
        .exists()
    )
    query = select(
        Appointment.resource_id,
        Appointment.period,
        Appointment.status,
        case((open_offers, None), else_=Appointment.hold_expires_at).label("hold_expires_at"),
    ).where(
        Appointment.resource_id.in_(ids),
        Appointment.status.in_(sorted(slots.ACTIVE_STATUSES)),
        Appointment.period.overlaps(period),
    )
    busy: dict[uuid.UUID, list[slots.Busy]] = defaultdict(list)
    for row in await conn.execute(query):
        busy[row.resource_id].append(
            slots.Busy(row.period.lower, row.period.upper, row.status, row.hold_expires_at)
        )
    return busy


def _applies(exception: dict[str, Any], resource_id: uuid.UUID, kind: str) -> bool:
    return exception["kind"] == kind and exception["resource_id"] in (None, resource_id)


def _intervals(
    exceptions: list[dict[str, Any]], resource_id: uuid.UUID, kind: str
) -> tuple[slots.Interval, ...]:
    return tuple(
        (e["period"].lower, e["period"].upper) for e in exceptions if _applies(e, resource_id, kind)
    )


async def _blocks(
    conn: AsyncConnection, ids: list[uuid.UUID], first: date, last: date
) -> dict[uuid.UUID, list[slots.WeeklyBlock]]:
    query = select(ScheduleBlock.__table__).where(
        ScheduleBlock.resource_id.in_(ids),
        ScheduleBlock.valid.overlaps(Range(first, last + ONE_DAY, bounds="[)")),
    )
    blocks: dict[uuid.UUID, list[slots.WeeklyBlock]] = defaultdict(list)
    for row in (await conn.execute(query)).mappings():
        valid_from, valid_to = range_dates(row["valid"])
        blocks[row["resource_id"]].append(
            slots.WeeklyBlock(
                row["weekday"],
                row["minutes"].lower,
                row["minutes"].upper,
                valid_from or date.min,  # unbounded below: always valid so far
                valid_to,
                row["location_id"],
            )
        )
    return blocks


async def interval_availability(
    conn: AsyncConnection,
    *,
    service_id: uuid.UUID,
    resource_ids: Sequence[uuid.UUID],
    window_from: datetime | None,
    window_to: datetime | None,
    part_of_day: slots.PartOfDay | None,
    party_size: int | None,
    limit: int | None,
    now: datetime,
) -> Availability:
    ctx = await _context(conn, service_id, "interval")
    result = await find_slots(
        conn,
        ctx,
        resource_ids=resource_ids,
        window_from=window_from,
        window_to=window_to,
        part_of_day=part_of_day,
        party_size=party_size,
        limit=limit or ctx.slots_shown,
        now=now,
    )
    return Availability(ctx, result)


async def find_slots(
    conn: AsyncConnection,
    ctx: Context,
    *,
    resource_ids: Sequence[uuid.UUID] = (),
    window_from: datetime | None = None,
    window_to: datetime | None = None,
    part_of_day: slots.PartOfDay | None = None,
    party_size: int | None = None,
    limit: int,
    now: datetime,
    include_taken: bool = False,
) -> slots.SlotResult:
    """Slots of an interval service (`ctx`), nearest first; `include_taken`: every slot of
    the schedule, whether or not appointments occupy it."""
    policy, service = ctx.policy, ctx.service
    request = slots.SlotRequest(
        now=now,
        time_zone=ctx.time_zone,
        duration_minutes=service["duration_minutes"],
        buffer_minutes=service["buffer_minutes"],
        min_lead_minutes=policy.min_lead_minutes,
        max_horizon_days=policy.max_horizon_days,
        window_from=window_from,
        window_to=window_to,
        part_of_day=part_of_day,
        party_size=party_size,
        limit=limit,
    )
    resources = await _resources(conn, service["id"], resource_ids)
    schedules = await _schedules(conn, resources, request, include_taken) if resources else []
    return slots.find_slots(schedules, request)


async def scheduled_slots(
    conn: AsyncConnection,
    ctx: Context,
    *,
    resource_ids: Sequence[uuid.UUID] = (),
    window_from: datetime | None,
    window_to: datetime | None,
    party_size: int | None = None,
    now: datetime,
) -> list[slots.Slot]:
    """Every slot the schedule has in the window and the booking window, free or taken: the
    times a waitlist can wait for (SPEC Flow D)."""
    result = await find_slots(
        conn,
        ctx,
        resource_ids=resource_ids,
        window_from=window_from,
        window_to=window_to,
        party_size=party_size,
        limit=ALL_SLOTS,
        now=now,
        include_taken=True,
    )
    return result.slots


async def _schedules(
    conn: AsyncConnection,
    resources: list[dict[str, Any]],
    request: slots.SlotRequest,
    include_taken: bool = False,
) -> list[slots.ResourceSchedule]:
    earliest, latest = slots.booking_window(request)
    if request.window_from is not None:
        earliest = max(earliest, request.window_from)
    if request.window_to is not None:
        latest = min(latest, request.window_to)
    # Openings may start a day before and slots end a day after the start range.
    lower, upper = earliest - ONE_DAY, max(earliest, latest) + 2 * ONE_DAY
    period = Range(lower, upper, bounds="[)")
    ids = [r["id"] for r in resources]
    tz = request.time_zone
    blocks = await _blocks(conn, ids, lower.astimezone(tz).date(), upper.astimezone(tz).date())
    exceptions = await _exceptions(conn, ids, period)
    busy: dict[uuid.UUID, list[slots.Busy]] = (
        defaultdict(list) if include_taken else await _busy(conn, ids, period)
    )
    return [
        slots.ResourceSchedule(
            resource_id=r["id"],
            name=r["name"],
            capacity=r["capacity"],
            seats=r["seats"],
            default_location_id=r["default_location_id"],
            blocks=tuple(blocks[r["id"]]),
            closures=_intervals(exceptions, r["id"], "closed"),
            extra_openings=_intervals(exceptions, r["id"], "extra_open"),
            busy=tuple(busy[r["id"]]),
        )
        for r in resources
    ]


async def stay_availability(
    conn: AsyncConnection,
    *,
    service_id: uuid.UUID,
    check_in: date,
    check_out: date,
    guests: int,
    now: datetime,
) -> StayAvailability:
    """BR-17. Raises 422 `stay_rule_violation` (with `violations`) when stay rules rule out
    every room type that could host the guests."""
    ctx = await _context(conn, service_id, "night_range")
    request = slots.StayRequest(
        now=now,
        time_zone=ctx.time_zone,
        check_in=check_in,
        check_out=check_out,
        guests=guests,
        check_in_time=ctx.service["check_in_time"],
        check_out_time=ctx.service["check_out_time"],
        min_lead_minutes=ctx.policy.min_lead_minutes,
        max_horizon_days=ctx.policy.max_horizon_days,
    )
    resources = await _resources(conn, service_id)
    rooms = await _rooms(conn, resources, request) if resources else []
    rules = await _stay_rules(conn, {r.room_type for r in rooms if r.room_type}, request)
    try:
        result = slots.find_stay(rooms, rules, request)
    except slots.StayRuleViolation as error:
        violations = [{"room_type": v.room_type, "rule": v.rule} for v in error.violations]
        raise AppError(
            422,
            "stay_rule_violation",
            "the stay breaks the stay rules of every room type",
            {"violations": violations},
        ) from None
    return StayAvailability(ctx, result)


async def _rooms(
    conn: AsyncConnection, resources: list[dict[str, Any]], request: slots.StayRequest
) -> list[slots.Room]:
    tz = request.time_zone
    period = Range(
        datetime.combine(request.check_in, request.check_in_time, tz),
        datetime.combine(request.check_out, request.check_out_time, tz),
        bounds="[)",
    )
    ids = [r["id"] for r in resources]
    exceptions = await _exceptions(conn, ids, period)
    busy = await _busy(conn, ids, period)
    return [
        slots.Room(
            resource_id=r["id"],
            name=r["name"],
            room_type=r["room_type"],
            seats=r["seats"],
            capacity=r["capacity"],
            closures=_intervals(exceptions, r["id"], "closed"),
            busy=tuple(busy[r["id"]]),
        )
        for r in resources
    ]


async def _stay_rules(
    conn: AsyncConnection, room_types: set[str], request: slots.StayRequest
) -> list[slots.StayRuleData]:
    """Rules covering the arrival or the departure date of these room types."""
    if not room_types:
        return []
    covers: list[ColumnElement[bool]] = [
        StayRule.dates.contains(day) for day in (request.check_in, request.check_out)
    ]
    query = select(StayRule.__table__).where(StayRule.room_type.in_(room_types), or_(*covers))
    rules = []
    for row in (await conn.execute(query)).mappings():
        first, last = range_dates(row["dates"])
        rules.append(
            slots.StayRuleData(
                room_type=row["room_type"],
                date_from=first or date.min,  # unbounded ends are open
                date_to=last or date.max,
                min_nights=row["min_nights"],
                max_nights=row["max_nights"],
                closed_to_arrival=row["closed_to_arrival"],
                closed_to_departure=row["closed_to_departure"],
                min_advance_days=row["min_advance_days"],
                max_advance_days=row["max_advance_days"],
            )
        )
    return rules
