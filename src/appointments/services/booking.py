"""Booking use cases (SPEC 10.2 Booking, Flow A steps 7-9, Flow C): holds and commits."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.errors import EXCLUSION_VIOLATION, sqlstate
from appointments.db.models import Appointment, Client
from appointments.db.repositories.appointments import insert_appointment
from appointments.domain import booking as rules
from appointments.domain.appointment_states import InvalidTransitionError, transition
from appointments.domain.clients import ClientContact
from appointments.errors import AppError, not_found
from appointments.ports.random import RandomSource
from appointments.services import clients
from appointments.services.availability import Context, find_slots, service_context

ALL_SLOTS = 100_000  # alternatives are ranked over the whole booking window


@dataclass(frozen=True)
class HoldRequest:
    service_id: uuid.UUID
    resource_id: uuid.UUID
    start: datetime
    party_size: int | None
    contact: ClientContact
    client_name: str | None


@dataclass(frozen=True)
class CommitRequest:
    hold_id: uuid.UUID
    booking_data: dict[str, Any]
    preferred_channel: str | None


@dataclass(frozen=True)
class Booked:
    """An appointment row with the service context it was read under."""

    appointment: dict[str, Any]
    context: Context


async def create_hold(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    request: HoldRequest,
    now: datetime,
    random: RandomSource,
) -> Booked:
    """BR-04: expired holds are released first; `start` must be a free slot of the resource,
    else 409 `slot_taken` with the nearest alternatives. The database has the last word."""
    ctx = await service_context(conn, request.service_id)
    if ctx.service["slot_type"] != "interval":
        raise AppError(422, "invalid_request", "only interval services can be held")
    _check_window(ctx, request.start, now)
    client = await clients.find_or_create(conn, company_id, request.contact, request.client_name)
    _check_not_blocked(_restriction(client, now))
    await conn.execute(select(func.expire_holds(request.resource_id, now)))
    if not await _is_free_slot(conn, ctx, request, now):
        raise await _slot_taken(conn, ctx, request, now)
    end = request.start + timedelta(minutes=ctx.service["duration_minutes"])
    try:
        row = await insert_appointment(
            conn,
            {
                "company_id": company_id,
                "client_id": client["id"],
                "service_id": request.service_id,
                "resource_id": request.resource_id,
                "period": Range(request.start, end, bounds="[)"),
                "party_size": request.party_size,
                "status": "held",
                "hold_purpose": "client",
                "hold_expires_at": now + timedelta(minutes=ctx.policy.hold_minutes),
                "created_via": "api",
            },
            random,
        )
    except IntegrityError as error:
        if sqlstate(error) != EXCLUSION_VIOLATION:
            raise
        raise await _slot_taken(conn, ctx, request, now) from None
    return Booked(row, ctx)


async def _is_free_slot(
    conn: AsyncConnection, ctx: Context, request: HoldRequest, now: datetime
) -> bool:
    found = await find_slots(
        conn,
        ctx,
        resource_ids=[request.resource_id],
        window_from=request.start,
        window_to=request.start + timedelta(seconds=1),
        party_size=request.party_size,
        limit=1,
        now=now,
    )
    return any(
        s.start == request.start and s.resource_id == request.resource_id for s in found.slots
    )


async def _slot_taken(
    conn: AsyncConnection, ctx: Context, request: HoldRequest, now: datetime
) -> AppError:
    found = await find_slots(conn, ctx, party_size=request.party_size, limit=ALL_SLOTS, now=now)
    tz = ctx.time_zone
    alternatives = [
        {
            "start": s.start.astimezone(tz).isoformat(),
            "end": s.end.astimezone(tz).isoformat(),
            "resource_id": str(s.resource_id),
            "resource_name": s.resource_name,
            "location_id": s.location_id and str(s.location_id),
        }
        for s in rules.nearest(found.slots, request.start, ctx.slots_shown)
    ]
    return AppError(409, "slot_taken", "the slot is not free", {"alternatives": alternatives})


def _check_window(ctx: Context, start: datetime, now: datetime) -> None:
    policy = ctx.policy
    if not rules.in_booking_window(start, now, policy.min_lead_minutes, policy.max_horizon_days):
        raise AppError(422, "booking_window", "the slot is outside the booking window")


async def commit(conn: AsyncConnection, request: CommitRequest, now: datetime) -> Booked:
    """BR-04: the client's hold becomes `booked` with the fee snapshot (BR-14)."""
    hold = await _locked(conn, request.hold_id)
    if hold is None or hold["client_id"] is None:
        raise not_found()  # waitlist-offer holds are accepted through their offer
    expired = hold["status"] == "held" and hold["hold_expires_at"] <= now
    if hold["status"] == "expired" or expired:
        raise AppError(409, "hold_expired", "the hold has expired; choose a slot again")
    status = _transition(hold["status"], "booked")
    ctx = await service_context(conn, hold["service_id"])
    await _check_booking_rules(conn, ctx, hold, request.booking_data, now)
    changes = {
        "status": status,
        "booked_at": now,
        "booking_data": request.booking_data,
        "fee_amount": ctx.service["fee_amount"],
        "fee_currency": ctx.service["fee_currency"],
        "fee_kind": ctx.service["fee_kind"],
    }
    row = await _update(conn, hold, changes, now)
    if request.preferred_channel is not None:
        await conn.execute(
            update(Client)
            .where(Client.id == hold["client_id"])
            .values(preferred_channel=request.preferred_channel, updated_at=now)
        )
    return Booked(row, ctx)


async def _check_booking_rules(
    conn: AsyncConnection,
    ctx: Context,
    hold: dict[str, Any],
    booking_data: dict[str, Any],
    now: datetime,
) -> None:
    """At commit, in this order: missing_fields, booking_window, client_restricted,
    client_limit (all 422)."""
    missing = rules.missing_fields(ctx.service["required_fields"], booking_data)
    if missing:
        raise AppError(
            422,
            "missing_fields",
            "required booking fields are missing",
            {"missing_fields": missing},
        )
    _check_window(ctx, hold["period"].lower, now)
    restriction = _restriction(await _client(conn, hold["client_id"]), now)
    _check_not_blocked(restriction)
    limit = rules.client_limit(ctx.policy.max_active_per_client_service, restriction)
    if await _active_count(conn, hold["client_id"], hold["service_id"], now) >= limit:
        raise AppError(422, "client_limit", "too many active appointments for this service")


async def _client(conn: AsyncConnection, client_id: uuid.UUID) -> dict[str, Any]:
    row = (await conn.execute(select(Client).where(Client.id == client_id))).mappings().one()
    return dict(row)


def _restriction(client: dict[str, Any], now: datetime) -> rules.Restriction | None:
    return rules.active_restriction(client["restriction"], client["restricted_until"], now)


def _check_not_blocked(restriction: rules.Restriction | None) -> None:
    if restriction is not None and restriction.action == "block":
        raise AppError(422, "client_restricted", "online booking is blocked for this client")


async def _active_count(
    conn: AsyncConnection, client_id: uuid.UUID, service_id: uuid.UUID, now: datetime
) -> int:
    """BR-08: the client's booked or confirmed appointments of the service not yet over."""
    count = await conn.scalar(
        select(func.count())
        .select_from(Appointment)
        .where(
            Appointment.client_id == client_id,
            Appointment.service_id == service_id,
            Appointment.status.in_(rules.COUNTED_STATUSES),
            func.upper(Appointment.period) > now,
        )
    )
    return int(count or 0)


async def _locked(conn: AsyncConnection, appointment_id: uuid.UUID) -> dict[str, Any] | None:
    query = select(Appointment).where(Appointment.id == appointment_id).with_for_update()
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


def _transition(current: str, target: str) -> str:
    try:
        return transition(current, target)
    except InvalidTransitionError as error:
        raise AppError(409, "invalid_transition", str(error)) from None


async def _update(
    conn: AsyncConnection, row: dict[str, Any], changes: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """Every change bumps `version` (SPEC 10.1 optimistic concurrency)."""
    result = await conn.execute(
        update(Appointment)
        .where(Appointment.id == row["id"])
        .values(**changes, version=Appointment.version + 1, updated_at=now)
        .returning(Appointment)
    )
    return dict(result.mappings().one())
