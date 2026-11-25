"""Schedule blocks, exceptions and stay rules (SPEC 10.2 Admin, 11.3, BR-18)."""

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Resource, ScheduleBlock, ScheduleException, StayRule
from appointments.errors import AppError
from appointments.services import crud
from appointments.services.catalogue import SCHEDULE_CONSTRAINTS, location_mode

ACTIVE_STATUSES = ("held", "booked", "confirmed")
STAY_CONSTRAINTS = {
    "stay_rules_no_overlap": AppError(
        409, "stay_rule_overlap", "another rule for this room type covers some of these dates"
    )
}
ONE_DAY = timedelta(days=1)


def date_range(first: date, last: date | None) -> Range[date]:
    """Inclusive dates to a half-open `daterange`; no last date means open-ended."""
    return Range(first, None if last is None else last + ONE_DAY, bounds="[)")


def range_dates(value: Range[date]) -> tuple[date | None, date | None]:
    return value.lower, None if value.upper is None else value.upper - ONE_DAY


def _invalid(detail: str) -> AppError:
    return AppError(422, "invalid_request", detail)


async def create_block(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    resource_id: uuid.UUID,
    *,
    weekday: int,
    start_minute: int,
    end_minute: int,
    valid_from: date,
    valid_to: date | None,
    location_id: uuid.UUID | None,
    now: datetime,
) -> dict[str, Any]:
    """BR-18: in `fixed` mode the block uses the resource's default location; in
    `per_schedule_block` mode the block names it (required for people)."""
    resource = await crud.get(conn, Resource, resource_id)
    if await location_mode(conn) == "fixed":
        if location_id is not None:
            raise _invalid("in fixed location mode blocks use the resource's default location")
        location_id = resource["default_location_id"]
    elif location_id is None and resource["kind"] == "person":
        raise _invalid("in per_schedule_block mode a person's block must name its location")
    values = {
        "company_id": company_id,
        "resource_id": resource_id,
        "weekday": weekday,
        "minutes": Range(start_minute, end_minute, bounds="[)"),
        "valid": date_range(valid_from, valid_to),
        "location_id": location_id,
        "created_at": now,
    }
    return await crud.create(conn, ScheduleBlock, values, SCHEDULE_CONSTRAINTS)


async def blocks_of(conn: AsyncConnection, resource_id: uuid.UUID) -> list[dict[str, Any]]:
    await crud.get(conn, Resource, resource_id)
    query = (
        select(ScheduleBlock.__table__)
        .where(ScheduleBlock.resource_id == resource_id)
        .order_by(ScheduleBlock.weekday, func.lower(ScheduleBlock.minutes), ScheduleBlock.id)
    )
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def affected_appointments(
    conn: AsyncConnection, resource_id: uuid.UUID | None, period: Range[datetime]
) -> list[dict[str, Any]]:
    """Active appointments overlapping a closure (Flow C, company-initiated changes)."""
    query = (
        select(Appointment.__table__)
        .where(Appointment.status.in_(ACTIVE_STATUSES), Appointment.period.overlaps(period))
        .order_by(func.lower(Appointment.period), Appointment.id)
    )
    if resource_id is not None:
        query = query.where(Appointment.resource_id == resource_id)
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def create_exception(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    *,
    resource_id: uuid.UUID | None,
    kind: str,
    start: datetime,
    end: datetime,
    reason: str | None,
    now: datetime,
) -> dict[str, Any]:
    if resource_id is not None:
        await _known_resource(conn, resource_id)
    period = Range(start, end, bounds="[)")
    row = await crud.create(
        conn,
        ScheduleException,
        {
            "company_id": company_id,
            "resource_id": resource_id,
            "kind": kind,
            "period": period,
            "reason": reason,
            "created_at": now,
        },
    )
    affected = await affected_appointments(conn, resource_id, period) if kind == "closed" else []
    return {**row, "affected_appointments": affected}


async def _known_resource(conn: AsyncConnection, resource_id: uuid.UUID) -> None:
    exists = await conn.scalar(select(func.count()).where(Resource.id == resource_id))
    if not exists:
        raise _invalid("unknown resource")


async def create_stay_rule(
    conn: AsyncConnection, company_id: uuid.UUID, values: dict[str, Any], now: datetime
) -> dict[str, Any]:
    first, last = values.pop("date_from"), values.pop("date_to")
    row = {**values, "company_id": company_id, "dates": date_range(first, last), "created_at": now}
    return await crud.create(conn, StayRule, row, STAY_CONSTRAINTS)
