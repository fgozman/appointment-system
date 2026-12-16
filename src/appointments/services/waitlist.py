"""Waitlist use cases (SPEC Flow D, BR-16): join, read, leave."""

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.errors import EXCLUSION_VIOLATION, sqlstate
from appointments.db.models import Client, Resource, ServiceResource, WaitlistEntry, WaitlistOffer
from appointments.db.repositories.appointments import insert_appointment
from appointments.domain import booking as booking_rules
from appointments.domain import waitlist as rules
from appointments.domain.appointment_states import InvalidTransitionError
from appointments.domain.clients import ClientContact
from appointments.domain.reminders import QuietHours, after_quiet_hours
from appointments.errors import AppError, not_found
from appointments.ports.clock import Clock
from appointments.ports.random import RandomSource
from appointments.services import (
    booking,
    clients,
    company_settings,
    no_shows,
    notifications,
    webhooks,
)
from appointments.services.availability import Context, scheduled_slots, service_context
from appointments.services.notices import Notices


@dataclass(frozen=True)
class JoinRequest:
    service_id: uuid.UUID
    resource_id: uuid.UUID | None
    wanted_from: datetime
    wanted_to: datetime
    contact: ClientContact
    client_name: str | None
    preferred_times: list[dict[str, Any]] = field(default_factory=list)
    party_size: int | None = None
    booking_data: dict[str, Any] = field(default_factory=dict)
    preferred_channel: str | None = None
    consents: tuple[str, ...] = ()


@dataclass(frozen=True)
class Entry:
    row: dict[str, Any]
    time_zone: ZoneInfo


async def join(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    request: JoinRequest,
    now: datetime,
    notices: Notices,
) -> Entry:
    """Interval services only; the range must end in the future; checked in this order:
    `outside_schedule`, `missing_fields`, `client_restricted`, `waitlist_limit` (all 422).
    The entry stays active until the end of its range."""
    ctx = await service_context(conn, request.service_id)
    if ctx.service["slot_type"] != "interval":
        raise AppError(422, "invalid_request", "only interval services have a waitlist")
    if request.wanted_to <= now:
        raise AppError(422, "invalid_request", "the range must end in the future")
    if request.resource_id is not None:
        await _check_delivers(conn, request.service_id, request.resource_id)
    await _check_scheduled(conn, ctx, request, now)
    missing = booking_rules.missing_fields(ctx.service["required_fields"], request.booking_data)
    if missing:
        raise AppError(
            422,
            "missing_fields",
            "required booking fields are missing",
            {"missing_fields": missing},
        )
    client = await clients.find_or_create(conn, company_id, request.contact, request.client_name)
    client = await _locked_client(conn, client["id"])  # serialises the limit check
    standing = await no_shows.standing_of(
        conn, client, ctx.policy.no_show_policy, ctx.time_zone, now
    )
    no_shows.check_not_blocked(standing)
    await _check_limit(conn, client["id"])
    result = await conn.execute(
        insert(WaitlistEntry)
        .values(
            company_id=company_id,
            client_id=client["id"],
            service_id=request.service_id,
            resource_id=request.resource_id,
            wanted=Range(request.wanted_from, request.wanted_to, bounds="[)"),
            preferred_times=request.preferred_times,
            party_size=request.party_size,
            booking_data=request.booking_data,
            joined_at=now,
            expires_at=request.wanted_to,
        )
        .returning(WaitlistEntry)
    )
    row = dict(result.mappings().one())
    if request.preferred_channel is not None:
        await conn.execute(
            update(Client)
            .where(Client.id == client["id"])
            .values(preferred_channel=request.preferred_channel, updated_at=now)
        )
    await notifications.record_consents(
        conn, company_id, client["id"], request.consents, "api", now
    )
    await notices.notify_entry(conn, "waitlist_joined", row, now)
    return Entry(row, ctx.time_zone)


async def _check_delivers(
    conn: AsyncConnection, service_id: uuid.UUID, resource_id: uuid.UUID
) -> None:
    found = await conn.scalar(
        select(ServiceResource.resource_id).where(
            ServiceResource.service_id == service_id, ServiceResource.resource_id == resource_id
        )
    )
    if found is None:
        raise AppError(422, "invalid_request", "the resource does not deliver this service")


async def _check_scheduled(
    conn: AsyncConnection, ctx: Context, request: JoinRequest, now: datetime
) -> None:
    """Only a scheduled time (free or taken, in the booking window, at a preferred time) can
    ever be offered, so a range without one is refused."""
    scheduled = await scheduled_slots(
        conn,
        ctx,
        resource_ids=[request.resource_id] if request.resource_id else [],
        window_from=request.wanted_from,
        window_to=request.wanted_to,
        party_size=request.party_size,
        now=now,
    )
    preferred = [rules.PreferredTime.from_json(p) for p in request.preferred_times]
    if not any(rules.matches_preferred_times(s.start, ctx.time_zone, preferred) for s in scheduled):
        raise AppError(422, "outside_schedule", "no scheduled time in the wanted range")


async def _locked_client(conn: AsyncConnection, client_id: uuid.UUID) -> dict[str, Any]:
    query = select(Client).where(Client.id == client_id).with_for_update()
    return dict((await conn.execute(query)).mappings().one())


async def _check_limit(conn: AsyncConnection, client_id: uuid.UUID) -> None:
    """BR-16: at most `max_waitlist_per_client` waiting or offered entries."""
    company = await company_settings.get_settings(conn)
    active = await conn.scalar(
        select(func.count())
        .select_from(WaitlistEntry)
        .where(
            WaitlistEntry.client_id == client_id,
            WaitlistEntry.status.in_(rules.ACTIVE_ENTRY_STATUSES),
        )
    )
    if int(active or 0) >= company["max_waitlist_per_client"]:
        raise AppError(422, "waitlist_limit", "too many active waitlist entries")


async def get_entry(
    conn: AsyncConnection, entry_id: uuid.UUID, client_id: uuid.UUID | None, lock: bool = False
) -> Entry:
    """With `client_id` (a client caller) only that client's entry; else 404."""
    query = select(WaitlistEntry).where(WaitlistEntry.id == entry_id)
    if lock:
        query = query.with_for_update()
    row = (await conn.execute(query)).mappings().one_or_none()
    if row is None or (client_id is not None and row["client_id"] != client_id):
        raise not_found()
    company = await company_settings.get_settings(conn)
    return Entry(dict(row), ZoneInfo(company["time_zone"]))


async def withdraw(
    conn: AsyncConnection,
    entry_id: uuid.UUID,
    client_id: uuid.UUID | None,
    now: datetime,
    notices: Notices,
) -> None:
    """`waiting | offered` → `withdrawn`; repeating it is a no-op; a fulfilled or expired
    entry → 409 `invalid_transition`. An open offer of the entry is declined and the next
    entries may be offered its slot."""
    await get_entry(conn, entry_id, client_id)  # 404 before taking any lock
    open_offer = await conn.scalar(
        select(WaitlistOffer.id).where(
            WaitlistOffer.entry_id == entry_id, WaitlistOffer.status == "open"
        )
    )
    locked = None if open_offer is None else await _lock_offer(conn, open_offer)
    entry = (await get_entry(conn, entry_id, client_id, lock=True)).row
    if entry["status"] == "withdrawn":
        return
    await _set_entry(conn, entry, "withdrawn", now)
    if locked is not None and locked.offer["status"] == "open":
        await _set_offer(conn, locked.offer, "declined", now, responded_at=now)
        await _next_round(conn, locked.offer, locked.hold, now, notices)


async def _set_entry(
    conn: AsyncConnection, entry: dict[str, Any], status: str, now: datetime, **values: Any
) -> None:
    try:
        rules.entry_transition(entry["status"], status)
    except InvalidTransitionError as error:
        raise AppError(409, "invalid_transition", str(error)) from None
    await conn.execute(
        update(WaitlistEntry).where(WaitlistEntry.id == entry["id"]).values(status=status, **values)
    )


# --- Offers (Flow D 1-4) --------------------------------------------------------------------


class Waitlist:
    """The capacity-freed hook (ports/waitlist.py): offers a freed slot to the waitlist
    inside the transaction that freed it. A released waitlist hold (it never had a client)
    is not offered again: its slot becomes public."""

    def __init__(self, clock: Clock, random: RandomSource, notices: Notices) -> None:
        self._clock = clock
        self._random = random
        self._notices = notices

    async def capacity_freed(self, conn: AsyncConnection, appointment: dict[str, Any]) -> None:
        if appointment["client_id"] is None:
            return
        await offer_freed_slot(conn, appointment, self._clock.now(), self._random, self._notices)


async def offer_freed_slot(
    conn: AsyncConnection,
    freed: Mapping[str, Any],
    now: datetime,
    random: RandomSource,
    notices: Notices,
) -> None:
    """Flow D 1-4 for the freed appointment's slot (interval services only): if the slot
    is still free, matching entries get the first round of offers; with `waitlist_first`
    the slot is held for them (client-less hold) until the round's offers expire."""
    ctx = await service_context(conn, freed["service_id"], require_active=False)
    if not ctx.service["active"] or ctx.service["slot_type"] != "interval":
        return
    slot = await _slot(conn, ctx, freed["resource_id"], freed["period"].lower)
    if not await booking.is_free_slot(conn, ctx, slot.resource_id, slot.start, None, now):
        return
    policy = ctx.policy.waitlist_policy
    send_at = await _send_time(conn, ctx, now)
    candidates = await _candidates(conn, ctx, slot, set(), send_at, now)
    expires_at = rules.offer_expiry(send_at, slot.start, policy)
    if not candidates or expires_at <= send_at:
        return
    hold = None
    if policy["waitlist_first"]:
        hold = await _hold(conn, freed["company_id"], slot, expires_at, random)
        if hold is None:
            return
    target = OfferTarget(freed["company_id"], slot, None if hold is None else hold["id"])
    await _offer_round(conn, ctx, target, candidates, send_at, expires_at, notices, now)


async def _send_time(conn: AsyncConnection, ctx: Context, now: datetime) -> datetime:
    """Offers are not sent in quiet hours (T-P7-10): a round found then goes out when
    they end, and its offer window starts there."""
    company = await company_settings.get_settings(conn)
    quiet = QuietHours(company["quiet_hours_start"], company["quiet_hours_end"], ctx.time_zone)
    return after_quiet_hours(now, quiet)


@dataclass(frozen=True)
class OfferTarget:
    """What a round offers: the slot, and the waitlist hold keeping it (None without
    `waitlist_first`)."""

    company_id: uuid.UUID
    slot: rules.FreedSlot
    hold_id: uuid.UUID | None


async def _slot(
    conn: AsyncConnection, ctx: Context, resource_id: uuid.UUID, start: datetime
) -> rules.FreedSlot:
    seats = await conn.scalar(select(Resource.seats).where(Resource.id == resource_id))
    end = start + timedelta(minutes=ctx.service["duration_minutes"])
    return rules.FreedSlot(ctx.service["id"], resource_id, start, end, seats)


async def _hold(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    slot: rules.FreedSlot,
    expires_at: datetime,
    random: RandomSource,
) -> dict[str, Any] | None:
    """Flow D 3: a hold without a client; None if the slot was taken meanwhile."""
    return await _insert_hold(
        conn,
        {
            "company_id": company_id,
            "client_id": None,
            "service_id": slot.service_id,
            "resource_id": slot.resource_id,
            "period": Range(slot.start, slot.end, bounds="[)"),
            "hold_expires_at": expires_at,
        },
        random,
    )


async def _insert_hold(
    conn: AsyncConnection, values: dict[str, Any], random: RandomSource
) -> dict[str, Any] | None:
    """A `waitlist_offer` hold; None when the database refuses the slot (taken)."""
    held = {"status": "held", "hold_purpose": "waitlist_offer", "created_via": "api"}
    try:
        return await insert_appointment(conn, values | held, random)
    except IntegrityError as error:
        if sqlstate(error) != EXCLUSION_VIOLATION:
            raise
        return None


async def _candidates(
    conn: AsyncConnection,
    ctx: Context,
    slot: rules.FreedSlot,
    already_offered: set[uuid.UUID],
    send_at: datetime,
    now: datetime,
) -> list[rules.Candidate]:
    """Waiting entries matching the slot (Flow D 2) in policy order, without entries that
    already had an offer for this slot or `max_offers_per_entry_per_day` offers on the
    company-local day of `send_at`, clients blocked from booking (BR-15) and clients
    without a channel to reach them (BR-12)."""
    query = select(WaitlistEntry).where(
        WaitlistEntry.service_id == slot.service_id,
        WaitlistEntry.status == "waiting",
        WaitlistEntry.wanted.contains(slot.start),
        or_(WaitlistEntry.resource_id.is_(None), WaitlistEntry.resource_id == slot.resource_id),
    )
    rows = [dict(r) for r in (await conn.execute(query)).mappings()]
    found = [
        c
        for c in map(rules.Candidate.from_row, rows)
        if c.id not in already_offered and rules.matches(c, slot, ctx.time_zone)
    ]
    capped = await _offered_today(conn, [c.id for c in found], ctx, send_at)
    found = [c for c in found if c.id not in capped]
    found = [c for c in found if not await _blocked(conn, ctx, c.client_id, now)]
    found = [c for c in found if await _reachable(conn, c.client_id)]
    return rules.in_priority_order(found, ctx.policy.waitlist_policy["priority"])


async def _offered_today(
    conn: AsyncConnection, entry_ids: list[uuid.UUID], ctx: Context, send_at: datetime
) -> set[uuid.UUID]:
    """Entries that reached `max_offers_per_entry_per_day` on the day of `send_at`."""
    if not entry_ids:
        return set()
    first, last = rules.local_day(send_at, ctx.time_zone)
    limit = ctx.policy.waitlist_policy["max_offers_per_entry_per_day"]
    query = (
        select(WaitlistOffer.entry_id)
        .where(
            WaitlistOffer.entry_id.in_(entry_ids),
            WaitlistOffer.offered_at >= first,
            WaitlistOffer.offered_at < last,
        )
        .group_by(WaitlistOffer.entry_id)
        .having(func.count() >= limit)
    )
    return set(await conn.scalars(query))


async def _blocked(
    conn: AsyncConnection, ctx: Context, client_id: uuid.UUID, now: datetime
) -> bool:
    client = await notifications.client_row(conn, client_id)
    policy = ctx.policy.no_show_policy
    standing = await no_shows.standing_of(conn, client, policy, ctx.time_zone, now)
    return standing.action == "block"


async def _reachable(conn: AsyncConnection, client_id: uuid.UUID) -> bool:
    return bool(await notifications.client_routes(conn, client_id, "waitlist_offer"))


async def _offer_round(
    conn: AsyncConnection,
    ctx: Context,
    target: OfferTarget,
    candidates: list[rules.Candidate],
    send_at: datetime,
    expires_at: datetime,
    notices: Notices,
    now: datetime,
) -> int:
    """Flow D 4: offers to the first entries per `offer_mode`; returns how many."""
    policy = ctx.policy.waitlist_policy
    count = rules.offers_per_round(policy["offer_mode"], policy["batch_size"], len(candidates))
    chosen = candidates[:count]
    for entry in chosen:
        result = await conn.execute(
            insert(WaitlistOffer)
            .values(
                company_id=target.company_id,
                entry_id=entry.id,
                hold_id=target.hold_id,
                resource_id=target.slot.resource_id,
                period=Range(target.slot.start, target.slot.end, bounds="[)"),
                offered_at=send_at,
                expires_at=expires_at,
            )
            .returning(WaitlistOffer)
        )
        offer = dict(result.mappings().one())
        entry_row = (await get_entry(conn, entry.id, None, lock=True)).row
        await _set_entry(conn, entry_row, "offered", now)
        message = await notices.offer_message(conn, "waitlist_offer", offer, entry.service_id)
        await notifications.notify_client(conn, entry.client_id, message, now, send_after=send_at)
        await webhooks.emit_offer(conn, "waitlist.offer_sent", offer, entry_row, now)
    return len(chosen)


# --- Accept and decline (Flow D 5-6) --------------------------------------------------------
#
# Lock order, everywhere: the slot (the waitlist hold, or an advisory lock on resource and
# start without one), then offers, then entries. Concurrent accepts of one slot queue on
# the slot, so exactly one books it (T-P7-06) and nobody deadlocks.


@dataclass(frozen=True)
class LockedOffer:
    offer: dict[str, Any]
    hold: dict[str, Any] | None


async def offer_client(conn: AsyncConnection, offer_id: uuid.UUID) -> uuid.UUID:
    """The client an offer was made to (the audit actor of an accept); unknown → 404."""
    client_id = await conn.scalar(
        select(WaitlistEntry.client_id)
        .join(WaitlistOffer, WaitlistOffer.entry_id == WaitlistEntry.id)
        .where(WaitlistOffer.id == offer_id)
    )
    if client_id is None:
        raise not_found()
    found: uuid.UUID = client_id
    return found


async def _lock_offer(conn: AsyncConnection, offer_id: uuid.UUID) -> LockedOffer:
    query = select(WaitlistOffer).where(WaitlistOffer.id == offer_id)
    first = (await conn.execute(query)).mappings().one_or_none()
    if first is None:
        raise not_found()
    hold = await _lock_slot(conn, dict(first))
    offer = (await conn.execute(query.with_for_update())).mappings().one()
    return LockedOffer(dict(offer), hold)


async def _lock_slot(conn: AsyncConnection, offer: Mapping[str, Any]) -> dict[str, Any] | None:
    if offer["hold_id"] is not None:
        return await booking.lock(conn, offer["hold_id"])
    key = f"waitlist-slot:{offer['resource_id']}:{offer['period'].lower.timestamp()}"
    await conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
    return None


def _check_open(offer: Mapping[str, Any], now: datetime) -> None:
    """409 `offer_taken`, `offer_expired` (also an open offer past its deadline), or
    `invalid_transition` (already accepted or declined)."""
    if offer["status"] == "taken":
        raise AppError(409, "offer_taken", "another client accepted this slot first")
    if offer["status"] == "expired" or (offer["status"] == "open" and offer["expires_at"] <= now):
        raise AppError(409, "offer_expired", "the offer has expired")
    if offer["status"] != "open":
        raise AppError(409, "invalid_transition", f"the offer is already {offer['status']}")


async def accept(
    conn: AsyncConnection,
    offer_id: uuid.UUID,
    now: datetime,
    notices: Notices,
    random: RandomSource,
) -> booking.Booked:
    """Flow D 5: the slot becomes the client's `booked` appointment (the commit's 422
    checks apply, with the entry's booking data); the entry is `fulfilled`; the slot's
    other open offers are `taken` and their clients told; their entries wait again."""
    locked = await _lock_offer(conn, offer_id)
    offer = locked.offer
    _check_open(offer, now)
    entry = (await get_entry(conn, offer["entry_id"], None, lock=True)).row
    ctx = await service_context(conn, entry["service_id"])
    wanted = {"client_id": entry["client_id"], "service_id": entry["service_id"]}
    await booking.check_booking_rules(
        conn, ctx, wanted | {"period": offer["period"]}, entry["booking_data"], now
    )
    held = locked.hold or await _client_hold(conn, ctx, offer, entry, now, random)
    if held["status"] != "held" or held["hold_expires_at"] <= now:
        raise AppError(409, "offer_taken", "the slot is no longer held for the waitlist")
    changes = booking.booking_changes(
        ctx, booking.checked_transition("held", "booked"), entry["booking_data"], now
    )
    changes |= {"client_id": entry["client_id"], "party_size": entry["party_size"]}
    row = await booking.update_appointment(conn, held, changes, now)
    accepted = await _set_offer(conn, offer, "accepted", now, responded_at=now)
    await _set_entry(conn, entry, "fulfilled", now, fulfilled_appointment_id=row["id"])
    await _close_others(conn, offer, now, notices)
    await booking.after_booking(conn, row, ctx, "booking_confirmed", now, notices)
    await webhooks.emit_appointment(conn, "appointment.booked", row, now)
    await webhooks.emit_offer(conn, "waitlist.offer_accepted", accepted, entry, now)
    return booking.Booked(row, ctx)


async def _client_hold(
    conn: AsyncConnection,
    ctx: Context,
    offer: Mapping[str, Any],
    entry: Mapping[str, Any],
    now: datetime,
    random: RandomSource,
) -> dict[str, Any]:
    """Without `waitlist_first`: the slot is held for the client now, if still free."""
    start = offer["period"].lower
    party_size = entry["party_size"]
    hold = None
    if await booking.is_free_slot(conn, ctx, offer["resource_id"], start, party_size, now):
        values = {
            "company_id": offer["company_id"],
            "client_id": entry["client_id"],
            "service_id": entry["service_id"],
            "resource_id": offer["resource_id"],
            "period": offer["period"],
            "hold_expires_at": offer["expires_at"],
        }
        hold = await _insert_hold(conn, values, random)
    if hold is None:
        raise AppError(409, "offer_taken", "the slot was booked by someone else")
    return hold


async def decline(
    conn: AsyncConnection, offer_id: uuid.UUID, now: datetime, notices: Notices
) -> dict[str, Any]:
    """Flow D 6: declined; the entry waits again and the next entries may be offered the
    slot. Declining twice is a no-op."""
    locked = await _lock_offer(conn, offer_id)
    offer = locked.offer
    if offer["status"] == "declined":
        return offer
    _check_open(offer, now)
    declined = await _set_offer(conn, offer, "declined", now, responded_at=now)
    entry = (await get_entry(conn, offer["entry_id"], None, lock=True)).row
    await _set_entry(conn, entry, "waiting", now)
    await _next_round(conn, offer, locked.hold, now, notices)
    return declined


async def claim_timed_out(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    """An open offer past its deadline. Not locked here: `time_out` locks the slot first
    (lock order); a second worker on the same offer finds it closed and moves on."""
    query = (
        select(WaitlistOffer)
        .where(
            WaitlistOffer.status == "open",
            WaitlistOffer.expires_at <= now,
            WaitlistOffer.id.not_in(skip),
        )
        .order_by(WaitlistOffer.expires_at, WaitlistOffer.id)
        .limit(1)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def time_out(
    conn: AsyncConnection, offer_id: uuid.UUID, now: datetime, notices: Notices
) -> None:
    """Flow D 6 timeout: `expired`, the entry waits again (`waitlist.offer_expired`), and
    the next entries may be offered the slot."""
    locked = await _lock_offer(conn, offer_id)
    offer = locked.offer
    if offer["status"] != "open" or offer["expires_at"] > now:
        return
    expired = await _set_offer(conn, offer, "expired", now)
    entry = (await get_entry(conn, offer["entry_id"], None, lock=True)).row
    await _set_entry(conn, entry, "waiting", now)
    await webhooks.emit_offer(conn, "waitlist.offer_expired", expired, entry, now)
    await _next_round(conn, offer, locked.hold, now, notices)


async def _next_round(
    conn: AsyncConnection,
    closed: Mapping[str, Any],
    hold: dict[str, Any] | None,
    now: datetime,
    notices: Notices,
) -> None:
    """Once every offer of the round is closed, the next matching entries (never one
    already offered this slot) get a round; the hold is extended by a fresh offer window.
    Nobody left, or no time left before the start: the hold is released (slot public)."""
    if await _open_offers(conn, closed) or (hold is not None and hold["status"] != "held"):
        return
    entry = (await get_entry(conn, closed["entry_id"], None)).row
    ctx = await service_context(conn, entry["service_id"], require_active=False)
    slot = await _slot(conn, ctx, closed["resource_id"], closed["period"].lower)
    offered = set(await conn.scalars(select(WaitlistOffer.entry_id).where(_same_slot(closed))))
    send_at = await _send_time(conn, ctx, now)
    candidates = []
    if ctx.service["active"]:
        candidates = await _candidates(conn, ctx, slot, offered, send_at, now)
    expires_at = rules.offer_expiry(send_at, slot.start, ctx.policy.waitlist_policy)
    if not candidates or expires_at <= send_at:
        await _release(conn, hold, now)
        return
    if hold is not None:
        await booking.update_appointment(conn, hold, {"hold_expires_at": expires_at}, now)
    elif not await booking.is_free_slot(conn, ctx, slot.resource_id, slot.start, None, now):
        return
    target = OfferTarget(closed["company_id"], slot, closed["hold_id"])
    await _offer_round(conn, ctx, target, candidates, send_at, expires_at, notices, now)


async def _open_offers(conn: AsyncConnection, offer: Mapping[str, Any]) -> int:
    count = await conn.scalar(
        select(func.count())
        .select_from(WaitlistOffer)
        .where(_same_slot(offer), WaitlistOffer.status == "open")
    )
    return int(count or 0)


async def _release(conn: AsyncConnection, hold: dict[str, Any] | None, now: datetime) -> None:
    """The waitlist hold expires and the slot becomes public (no new waitlist round)."""
    if hold is not None and hold["status"] == "held":
        expired = booking.checked_transition("held", "expired")
        await booking.update_appointment(conn, hold, {"status": expired}, now)


def _same_slot(offer: Mapping[str, Any]) -> Any:
    if offer["hold_id"] is not None:
        return WaitlistOffer.hold_id == offer["hold_id"]
    return (
        WaitlistOffer.hold_id.is_(None)
        & (WaitlistOffer.resource_id == offer["resource_id"])
        & (WaitlistOffer.period == offer["period"])
    )


async def _close_others(
    conn: AsyncConnection, accepted: Mapping[str, Any], now: datetime, notices: Notices
) -> None:
    query = (
        select(WaitlistOffer)
        .where(_same_slot(accepted), WaitlistOffer.status == "open")
        .order_by(WaitlistOffer.id)
        .with_for_update()
    )
    for other in [dict(r) for r in (await conn.execute(query)).mappings()]:
        await _set_offer(conn, other, "taken", now)
        entry = (await get_entry(conn, other["entry_id"], None, lock=True)).row
        await _set_entry(conn, entry, "waiting", now)
        message = await notices.offer_message(
            conn, "waitlist_offer_taken", other, entry["service_id"]
        )
        await notifications.notify_client(conn, entry["client_id"], message, now)


async def _set_offer(
    conn: AsyncConnection, offer: Mapping[str, Any], status: str, now: datetime, **values: Any
) -> dict[str, Any]:
    rules.offer_transition(offer["status"], status)
    result = await conn.execute(
        update(WaitlistOffer)
        .where(WaitlistOffer.id == offer["id"])
        .values(status=status, **values)
        .returning(WaitlistOffer)
    )
    return dict(result.mappings().one())


# --- Entry expiry (Flow D end) --------------------------------------------------------------


async def claim_expired_entry(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    """A waiting (or offered) entry whose range has ended, locked, skipping rows other
    workers hold. Entries with an open offer wait for that offer to close; an offer ends at
    the latest at its slot's start, which lies inside the range, so this never delays."""
    open_offer = (
        select(WaitlistOffer.id)
        .where(WaitlistOffer.entry_id == WaitlistEntry.id, WaitlistOffer.status == "open")
        .exists()
    )
    query = (
        select(WaitlistEntry)
        .where(
            WaitlistEntry.status.in_(rules.ACTIVE_ENTRY_STATUSES),
            WaitlistEntry.expires_at <= now,
            ~open_offer,
            WaitlistEntry.id.not_in(skip),
        )
        .order_by(WaitlistEntry.expires_at, WaitlistEntry.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def expire_entry(
    conn: AsyncConnection, entry: dict[str, Any], now: datetime, notices: Notices
) -> None:
    """`expired`; the client is told (`waitlist_expired`)."""
    await _set_entry(conn, entry, "expired", now)
    await notices.notify_entry(conn, "waitlist_expired", entry, now)
