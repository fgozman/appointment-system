"""Booking use cases (SPEC 10.2 Booking, Flow A steps 7-9, Flow C): holds and commits."""

import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.errors import EXCLUSION_VIOLATION, sqlstate
from appointments.db.models import Appointment, Client, Reminder, WaitlistOffer
from appointments.db.repositories.appointments import insert_appointment
from appointments.domain import booking as rules
from appointments.domain import no_shows as no_show_rules
from appointments.domain.appointment_states import InvalidTransitionError, transition
from appointments.domain.clients import ClientContact
from appointments.domain.no_shows import Standing
from appointments.domain.notifications import Route
from appointments.errors import AppError, CommittedRejection, not_found
from appointments.ports.random import RandomSource
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import clients, inbox, no_shows, notifications, reminders, webhooks
from appointments.services.availability import Context, find_slots, service_context
from appointments.services.notices import Notices

ALL_SLOTS = 100_000  # alternatives are ranked over the whole booking window


@dataclass(frozen=True)
class HoldRequest:
    service_id: uuid.UUID
    resource_id: uuid.UUID
    start: datetime
    party_size: int | None
    contact: ClientContact
    client_name: str | None
    created_via: str = "api"
    session_id: uuid.UUID | None = None


@dataclass(frozen=True)
class CommitRequest:
    hold_id: uuid.UUID
    booking_data: dict[str, Any]
    preferred_channel: str | None
    consents: tuple[str, ...] = ()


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
    no_shows.check_not_blocked(await _standing(conn, ctx, client, now))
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
                "created_via": request.created_via,
                "session_id": request.session_id,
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
    return await is_free_slot(
        conn, ctx, request.resource_id, request.start, request.party_size, now
    )


async def is_free_slot(
    conn: AsyncConnection,
    ctx: Context,
    resource_id: uuid.UUID,
    start: datetime,
    party_size: int | None,
    now: datetime,
) -> bool:
    """`start` is a slot of the resource as `GET /v1/availability` computes it."""
    found = await find_slots(
        conn,
        ctx,
        resource_ids=[resource_id],
        window_from=start,
        window_to=start + timedelta(seconds=1),
        party_size=party_size,
        limit=1,
        now=now,
    )
    return any(s.start == start and s.resource_id == resource_id for s in found.slots)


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


async def commit(
    conn: AsyncConnection, request: CommitRequest, now: datetime, notices: Notices
) -> Booked:
    """BR-04: the client's hold becomes `booked` with the fee snapshot (BR-14). Consents
    given with the booking are recorded; reminders are scheduled (BR-09) and the
    confirmation is queued (SPEC 9), all in the same transaction."""
    hold = await _live_hold(conn, request.hold_id, now)
    status = checked_transition(hold["status"], "booked")
    ctx = await service_context(conn, hold["service_id"])
    await check_booking_rules(conn, ctx, hold, request.booking_data, now)
    changes = booking_changes(ctx, status, request.booking_data, now)
    row = await _update(conn, hold, changes, now)
    if request.preferred_channel is not None:
        await conn.execute(
            update(Client)
            .where(Client.id == hold["client_id"])
            .values(preferred_channel=request.preferred_channel, updated_at=now)
        )
    await notifications.record_consents(
        conn, row["company_id"], row["client_id"], request.consents, "api", now
    )
    await after_booking(conn, row, ctx, "booking_confirmed", now, notices)
    await webhooks.emit_appointment(conn, "appointment.booked", row, now)
    return Booked(row, ctx)


async def after_booking(
    conn: AsyncConnection,
    row: dict[str, Any],
    ctx: Context,
    key: str,
    now: datetime,
    notices: Notices,
) -> None:
    await reminders.schedule(conn, row, ctx.policy.reminder_offsets_minutes, now)
    await notices.notify(conn, key, row, now)


async def _live_hold(conn: AsyncConnection, hold_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    """Locked client hold; 404 if unknown or client-less (waitlist-offer holds are accepted
    through their offer), 409 `hold_expired` once past its expiry or released."""
    hold = await _locked(conn, hold_id)
    if hold is None or hold["client_id"] is None:
        raise not_found()
    expired = hold["status"] == "held" and hold["hold_expires_at"] <= now
    if hold["status"] == "expired" or expired:
        raise AppError(409, "hold_expired", "the hold has expired; choose a slot again")
    return hold


def booking_changes(
    ctx: Context, status: str, booking_data: dict[str, Any], now: datetime
) -> dict[str, Any]:
    """Columns set when a hold becomes `booked`, with the fee snapshot (BR-14)."""
    return {
        "status": status,
        "booked_at": now,
        "booking_data": booking_data,
        "fee_amount": ctx.service["fee_amount"],
        "fee_currency": ctx.service["fee_currency"],
        "fee_kind": ctx.service["fee_kind"],
    }


async def check_booking_rules(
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
    standing = await _standing(conn, ctx, await _client(conn, hold["client_id"]), now)
    no_shows.check_not_blocked(standing)
    restriction = no_show_rules.restriction(standing)
    limit = rules.client_limit(ctx.policy.max_active_per_client_service, restriction)
    if await _active_count(conn, hold["client_id"], hold["service_id"], now) >= limit:
        raise AppError(422, "client_limit", "too many active appointments for this service")


async def _client(conn: AsyncConnection, client_id: uuid.UUID) -> dict[str, Any]:
    row = (await conn.execute(select(Client).where(Client.id == client_id))).mappings().one()
    return dict(row)


async def _standing(
    conn: AsyncConnection, ctx: Context, client: dict[str, Any], now: datetime
) -> Standing:
    """BR-15 under the service's effective no-show policy."""
    return await no_shows.standing_of(conn, client, ctx.policy.no_show_policy, ctx.time_zone, now)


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


def checked_transition(current: str, target: str) -> str:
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


async def get(
    conn: AsyncConnection,
    client_id: uuid.UUID | None,
    *,
    appointment_id: uuid.UUID | None = None,
    reference_code: str | None = None,
) -> Booked:
    """By id or reference code; with `client_id` (a client caller) only that client's."""
    query = select(Appointment)
    if appointment_id is not None:
        query = query.where(Appointment.id == appointment_id)
    if reference_code is not None:
        query = query.where(Appointment.reference_code == reference_code)
    row = (await conn.execute(query)).mappings().one_or_none()
    if row is None or (client_id is not None and row["client_id"] != client_id):
        raise not_found()
    return Booked(dict(row), await service_context(conn, row["service_id"], require_active=False))


async def confirm(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    client_id: uuid.UUID | None,
    expected_version: int | None,
    now: datetime,
) -> Booked:
    """Flow B 4: `booked` → `confirmed`; remaining reminders are skipped."""
    row = await owned(conn, appointment_id, client_id, expected_version)
    changes = {"status": checked_transition(row["status"], "confirmed"), "confirmed_at": now}
    confirmed = await changed(conn, row, changes, now)
    await reminders.skip_pending(conn, appointment_id)
    await webhooks.emit_appointment(conn, "appointment.confirmed", confirmed.appointment, now)
    return confirmed


async def owned(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    client_id: uuid.UUID | None,
    expected_version: int | None,
) -> dict[str, Any]:
    """Locked; another client's appointment is 404; a stale `If-Match` is 412."""
    row = await _locked(conn, appointment_id)
    if row is None or (client_id is not None and row["client_id"] != client_id):
        raise not_found()
    if expected_version is not None and expected_version != row["version"]:
        raise AppError(412, "version_mismatch", "the appointment has changed; read it again")
    return row


async def changed(
    conn: AsyncConnection, row: dict[str, Any], changes: dict[str, Any], now: datetime
) -> Booked:
    updated = await _update(conn, row, changes, now)
    return Booked(updated, await service_context(conn, row["service_id"], require_active=False))


async def cancel(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    client_id: uuid.UUID | None,
    expected_version: int | None,
    now: datetime,
    waitlist: CapacityFreedHook,
    notices: Notices,
    reply_route: Route | None = None,
) -> Booked:
    """Flow C cancel. A client (not staff) past the cutoff gets 422 `past_cutoff` and staff
    an inbox item (BR-11). Pending reminders are cancelled; the waitlist hook runs; a
    client's cancel is confirmed to them (`cancelled_by_client`), on `reply_route` when the
    cancel came as a reply to a message."""
    row = await owned(conn, appointment_id, client_id, expected_version)
    status = checked_transition(row["status"], "cancelled")
    ctx = await service_context(conn, row["service_id"], require_active=False)
    if client_id is not None:
        await check_cutoff(conn, ctx, row, "cancel", now)
    reason = "client_request" if client_id is not None else "staff_request"
    changes = {"status": status, "cancelled_at": now, "cancel_reason": reason}
    updated = await _update(conn, row, changes, now)
    await _released(conn, updated, waitlist)
    if reply_route is not None:
        await notices.reply(conn, "cancelled_by_client", updated, reply_route, now)
    elif client_id is not None:
        await notices.notify(conn, "cancelled_by_client", updated, now)
    await webhooks.emit_appointment(conn, "appointment.cancelled", updated, now)
    return Booked(updated, ctx)


async def check_cutoff(
    conn: AsyncConnection, ctx: Context, row: dict[str, Any], action: str, now: datetime
) -> None:
    cutoff = ctx.policy.cancellation_cutoff_minutes
    if rules.before_cutoff(row["period"].lower, now, cutoff):
        return
    await inbox.create_item(
        conn,
        row["company_id"],
        "past_cutoff",
        f"Client tried to {action} {row['reference_code']} after the cutoff",
        now,
        client_id=row["client_id"],
        appointment_id=row["id"],
    )
    raise CommittedRejection(
        422, "past_cutoff", f"too late to {action} online; the company has been told"
    )


async def _released(
    conn: AsyncConnection, appointment: dict[str, Any], waitlist: CapacityFreedHook
) -> None:
    """The appointment no longer occupies its slot: stop reminders, offer the waitlist."""
    await conn.execute(
        update(Reminder)
        .where(Reminder.appointment_id == appointment["id"], Reminder.status == "pending")
        .values(status="cancelled")
    )
    await waitlist.capacity_freed(conn, appointment)


async def reschedule(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    client_id: uuid.UUID | None,
    expected_version: int | None,
    hold_id: uuid.UUID,
    now: datetime,
    waitlist: CapacityFreedHook,
    notices: Notices,
) -> Booked:
    """Flow C reschedule in one transaction: the hold (same client and service) becomes
    `booked` with `rescheduled_from_id` and the booking data; the old appointment is
    cancelled (`rescheduled`). Clients are held to the cutoff (BR-11); BR-08 does not apply."""
    old = await owned(conn, appointment_id, client_id, expected_version)
    cancelled_status = checked_transition(old["status"], "cancelled")
    hold = await _live_hold(conn, hold_id, now)
    if (hold["client_id"], hold["service_id"]) != (old["client_id"], old["service_id"]):
        raise AppError(422, "invalid_request", "the hold must be for the same client and service")
    booked_status = checked_transition(hold["status"], "booked")
    ctx = await service_context(conn, old["service_id"])
    if client_id is not None:
        await check_cutoff(conn, ctx, old, "reschedule", now)
    _check_window(ctx, hold["period"].lower, now)
    cancelled = await _update(
        conn,
        old,
        {"status": cancelled_status, "cancelled_at": now, "cancel_reason": "rescheduled"},
        now,
    )
    changes = booking_changes(ctx, booked_status, old["booking_data"], now)
    new = await _update(conn, hold, changes | {"rescheduled_from_id": old["id"]}, now)
    await _released(conn, cancelled, waitlist)
    await after_booking(conn, new, ctx, "rescheduled", now, notices)
    await webhooks.emit_appointment(conn, "appointment.rescheduled", new, now)
    return Booked(new, ctx)


async def release_hold(
    conn: AsyncConnection, hold_id: uuid.UUID, now: datetime, waitlist: CapacityFreedHook
) -> None:
    """BR-04: `held` → `expired`, freeing the slot; an already expired hold is a no-op."""
    hold = await _locked(conn, hold_id)
    if hold is None or hold["client_id"] is None:
        raise not_found()
    if hold["status"] == "expired":
        return
    released = await _update(
        conn, hold, {"status": checked_transition(hold["status"], "expired")}, now
    )
    await waitlist.capacity_freed(conn, released)


async def release_session_holds(
    conn: AsyncConnection, session_id: uuid.UUID, now: datetime, waitlist: CapacityFreedHook
) -> None:
    """A session ends (closed, handed off, idle): its holds free their slots (Flow A6)."""
    holds = await conn.execute(
        select(Appointment.id).where(
            Appointment.session_id == session_id, Appointment.status == "held"
        )
    )
    for hold_id in holds.scalars().all():
        await release_hold(conn, hold_id, now, waitlist)


async def auto_cancel(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    now: datetime,
    waitlist: CapacityFreedHook,
    notices: Notices,
) -> Booked:
    """BR-10 `auto_cancel`: cancelled (`auto_deadline`), released, the client told."""
    row = await owned(conn, appointment_id, None, None)
    changes = {
        "status": checked_transition(row["status"], "cancelled"),
        "cancelled_at": now,
        "cancel_reason": "auto_deadline",
    }
    updated = await _update(conn, row, changes, now)
    await _released(conn, updated, waitlist)
    await notices.notify(conn, "auto_cancelled", updated, now)
    await webhooks.emit_appointment(conn, "appointment.auto_cancelled", updated, now)
    return Booked(updated, await service_context(conn, row["service_id"], require_active=False))


async def claim_expired_hold(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    """BR-04 job: one hold past its expiry, locked, skipping rows other workers hold. A
    waitlist hold with open offers is left to the offer-timeout job, which decides
    whether the next entries get it (Flow D 6)."""
    open_offers = (
        select(WaitlistOffer.id)
        .where(WaitlistOffer.hold_id == Appointment.id, WaitlistOffer.status == "open")
        .exists()
    )
    query = (
        select(Appointment)
        .where(
            Appointment.status == "held",
            Appointment.hold_expires_at <= now,
            ~open_offers,
            Appointment.id.not_in(skip),
        )
        .order_by(Appointment.hold_expires_at, Appointment.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def lock(conn: AsyncConnection, appointment_id: uuid.UUID) -> dict[str, Any] | None:
    return await _locked(conn, appointment_id)


async def update_appointment(
    conn: AsyncConnection, row: dict[str, Any], changes: dict[str, Any], now: datetime
) -> dict[str, Any]:
    return await _update(conn, row, changes, now)


async def expire_hold(
    conn: AsyncConnection, hold: dict[str, Any], now: datetime, waitlist: CapacityFreedHook
) -> None:
    released = await _update(
        conn, hold, {"status": checked_transition(hold["status"], "expired")}, now
    )
    await waitlist.capacity_freed(conn, released)
