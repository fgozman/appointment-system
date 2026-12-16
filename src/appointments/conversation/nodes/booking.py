"""`booking_actions` (SPEC 12.1; Flow A 2-11, A1, A2, A9): code that moves the booking on and
calls the same services as the Booking API. It decides the next question from what is
known: service (4), required fields (5), resource (6), slots (6), hold and summary (7-8),
commit (9-11); no slots → nearest ones and the waitlist (A1); a lost slot → alternatives
(A2); "change" at the summary releases the hold (A9).
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.conversation.dates import day_range
from appointments.conversation.deps import Deps
from appointments.conversation.state import Prompt, QuickReply, Reply, State, repeat_prompt
from appointments.db.models import Appointment, Client, Company, Location, Service
from appointments.domain import booking as rules
from appointments.domain.clients import ClientContact
from appointments.domain.slots import Slot
from appointments.domain.templates import fee_text, local_time
from appointments.errors import AppError, CommittedRejection
from appointments.services import booking, waitlist
from appointments.services.availability import (
    Context,
    find_slots,
    scheduled_slots,
    service_context,
    service_resources,
)

ALL_SLOTS = 100_000
COMMON_SERVICES = 5
LOST = ("slot_taken", "hold_expired", "booking_window")
UNRECOGNISED_LIMIT = 3
# Steps whose pending question is open-ended: an unrecognised answer lists the services.
OPEN_STEPS = (None, "intent", "choose_service")


@dataclass
class Turn:
    """Collects one turn's replies and state changes."""

    state: State
    deps: Deps
    conn: AsyncConnection
    changes: dict[str, Any] = field(default_factory=dict)
    replies: list[Reply] = field(default_factory=list)
    quick_replies: list[QuickReply] = field(default_factory=list)
    slots: list[dict[str, Any]] = field(default_factory=list)
    fee: dict[str, str] | None = None
    summary: dict[str, Any] | None = None
    repeated: dict[str, Any] | None = None  # this turn repeats the pending prompt

    def get(self, key: str, default: Any = None) -> Any:
        return self.changes.get(key, self.state.get(key, default))

    def set(self, **values: Any) -> None:
        self.changes.update(values)

    def say(self, key: str, **values: str) -> None:
        self.replies.append({"key": key, "values": values})

    def offer(self, quick_id: str, key: str, group: str | None = None, **values: str) -> None:
        quick: QuickReply = {"id": quick_id, "key": key, "values": values}
        if group is not None:
            quick["group"] = group
        self.quick_replies.append(quick)

    @property
    def now(self) -> datetime:
        return self.deps.clock.now()

    @property
    def company_id(self) -> uuid.UUID:
        return uuid.UUID(self.state["company_id"])

    def update(self) -> dict[str, Any]:
        if self.repeated is not None:
            return self.changes | self.repeated
        prompt: Prompt = {
            "replies": self.replies,
            "quick_replies": self.quick_replies,
            "slots": self.slots,
            "fee": self.fee,
            "summary": self.summary,
        }
        return self.changes | {
            "replies": self.replies,
            "quick_replies": self.quick_replies,
            "slots": self.slots,
            "fee": self.fee,
            "summary": self.summary,
            "prompt": prompt,
        }


async def booking_actions(state: State, deps: Deps) -> dict[str, Any]:
    async with deps.tenant(state) as conn:
        turn = Turn(state, deps, conn)
        if state.get("event") == "start":
            await _greet(turn)
        elif state.get("quick_reply"):
            await _on_quick_reply(turn, str(state["quick_reply"]))
        elif state.get("step") == "ask_field":
            await _on_field_answer(turn, str(state.get("inbound") or ""))
        else:
            await _on_understanding(turn)
        return turn.update()


# --- Greeting and the service list (Flow A 2, 4) ------------------------------------------


async def _greet(turn: Turn) -> None:
    name = await turn.conn.scalar(select(Company.name).where(Company.id == turn.company_id))
    turn.say("greeting", company=str(name))
    for service in await _common_services(turn.conn):
        turn.offer(f"service:{service['id']}", "label_name", name=service["name"])
    turn.set(step="intent")


async def _common_services(conn: AsyncConnection) -> list[dict[str, Any]]:
    """Active services, most booked first, then by name."""
    booked = (
        select(func.count(Appointment.id))
        .where(Appointment.service_id == Service.id, Appointment.status != "held")
        .scalar_subquery()
    )
    query = (
        select(Service.id, Service.name)
        .where(Service.active.is_(True))
        .order_by(booked.desc(), Service.name)
        .limit(COMMON_SERVICES)
    )
    return [dict(r) for r in (await conn.execute(query)).mappings()]


def _offer_services(turn: Turn, key: str = "choose_service") -> None:
    services = turn.state.get("services", [])
    candidates = set(turn.get("service_candidates") or [])
    listed = [s for s in services if not candidates or s["id"] in candidates]
    turn.say("choose_service_ambiguous" if candidates else key)
    for service in listed:
        turn.offer(f"service:{service['id']}", "label_name", name=service["name"])
    turn.set(step="choose_service")


# --- Client input ---------------------------------------------------------------------------


async def _on_quick_reply(turn: Turn, quick_id: str) -> None:
    kind, _, value = quick_id.partition(":")
    if kind == "service":
        turn.set(
            service_id=value,
            service_candidates=[],
            resource_id=None,
            resource_chosen=False,
            booking_data={},
            rescheduling=None,
        )
        await _advance(turn)
    elif kind == "resource":
        turn.set(resource_id=None if value == "any" else value, resource_chosen=True)
        await _advance(turn)
    elif kind == "slot":
        await _hold(turn, turn.state["slot_options"][quick_id])
    elif quick_id == "confirm":
        await _commit(turn)
    elif quick_id == "change":
        await _release(turn)
        await _advance(turn)
    elif kind == "day":  # the next free day: its slots, as if the client had typed it
        ctx = await service_context(turn.conn, uuid.UUID(turn.get("service_id")))
        start, end = day_range(date.fromisoformat(value), ctx.time_zone)
        turn.set(range_from=start.isoformat(), range_to=end.isoformat(), wanted_start=None)
        await _advance(turn)
    elif kind == "existing":
        await _on_existing(turn, value)
    elif quick_id == "waitlist:join":
        await _join_waitlist(turn)
    else:  # waitlist:no
        turn.say("waitlist_declined")
        turn.set(step="intent")


async def _on_field_answer(turn: Turn, answer: str) -> None:
    data = dict(turn.get("booking_data") or {})
    data[str(turn.state["asking_field"])] = answer.strip()
    turn.set(booking_data=data, asking_field=None)
    await _advance(turn)


# A typed answer to the waitlist offer (A1) acts as its quick reply.
WAITLIST_CHOICES = {"join_waitlist": "waitlist:join", "decline": "waitlist:no"}


async def _on_understanding(turn: Turn) -> None:
    understanding = turn.state.get("understanding")
    quick_id = _offered_choice(turn, understanding)
    if quick_id is not None:
        await _on_quick_reply(turn, quick_id)
        return
    if understanding is None or not _recognised(turn, understanding):
        count = int(turn.state.get("unrecognised") or 0) + 1
        turn.set(unrecognised=count)
        if count >= UNRECOGNISED_LIMIT:
            turn.set(handoff_reason="not_understood")  # A5
            return
        _not_understood(turn)
        return
    if turn.state.get("step") == "confirm" and understanding.get("reply_choice") == "confirm":
        await _commit(turn)
        return
    await _release(turn)
    await _advance(turn)


def _offered_choice(turn: Turn, understanding: dict[str, Any] | None) -> str | None:
    """The quick reply a typed waitlist answer stands for, if the pending prompt offers it."""
    quick_id = WAITLIST_CHOICES.get((understanding or {}).get("reply_choice") or "")
    offered = {q["id"] for q in (turn.state.get("prompt") or {}).get("quick_replies", [])}
    return quick_id if quick_id in offered else None


def _not_understood(turn: Turn) -> None:
    """An apology, then the pending question again with its options; with nothing specific
    pending (or a service still to pick), the services."""
    apology: Reply = {"key": "not_understood", "values": {}}
    if turn.state.get("step") in OPEN_STEPS or not turn.state.get("prompt"):
        turn.replies.append(apology)
        _offer_services(turn)
        return
    turn.repeated = repeat_prompt(turn.state, apology)


FACTS = ("service_text", "resource_text", "date_phrase", "part_of_day", "time", "party_size")


def _recognised(turn: Turn, understanding: dict[str, Any]) -> bool:
    """A named service the company does not offer is not understood; otherwise any intent
    but `other`, or any extracted fact, is."""
    if turn.state.get("service_unmatched"):
        return False
    return understanding["intent"] != "other" or any(understanding.get(k) for k in FACTS)


# --- The next question (Flow A 4-6) ---------------------------------------------------------


async def _advance(turn: Turn) -> None:
    service_id = turn.get("service_id")
    if not service_id:
        _offer_services(turn, "choose_service")
        return
    ctx = await service_context(turn.conn, uuid.UUID(service_id))
    turn.set(
        sensitive_keys=[f["key"] for f in ctx.service["required_fields"] if f.get("sensitive")]
    )
    if await _show_existing(turn, ctx):
        return
    missing = rules.missing_fields(ctx.service["required_fields"], turn.get("booking_data") or {})
    if missing:
        wanted = next(f for f in ctx.service["required_fields"] if f["key"] == missing[0])
        turn.say("ask_field", label=wanted["label"])
        turn.set(
            step="ask_field",
            asking_field=wanted["key"],
            asking_sensitive=bool(wanted.get("sensitive")),
        )
        return
    if not turn.get("resource_chosen"):
        resources = await service_resources(turn.conn, ctx.service["id"])
        if len(resources) > 1:
            turn.say("choose_resource")
            for resource in resources:
                turn.offer(f"resource:{resource['id']}", "label_name", name=resource["name"])
            turn.offer("resource:any", "label_any")
            turn.set(step="choose_resource")
            return
        turn.set(resource_chosen=True, resource_id=None)
    await _offer_slots(turn, ctx)


async def _offer_slots(turn: Turn, ctx: Context, lost_at: datetime | None = None) -> None:
    """Slots in the wanted range; else (A1) or after a lost slot (A2) the nearest ones."""
    resource_id = turn.get("resource_id")
    query: dict[str, Any] = {
        "resource_ids": [uuid.UUID(resource_id)] if resource_id else [],
        "party_size": turn.get("party_size"),
        "now": turn.now,
    }
    values = _slot_values(ctx)
    at = None if lost_at else _time(turn.get("wanted_start"))
    if lost_at is None:
        turn.set(wanted_start=None)  # used once: "change" lists the slots again
        wanted = await find_slots(
            turn.conn,
            ctx,
            window_from=_time(turn.get("range_from")),
            window_to=_time(turn.get("range_to")),
            limit=ALL_SLOTS if at else ctx.slots_shown,
            **query,
        )
        exact = next((s for s in wanted.slots if s.start == at), None)
        if exact is not None:  # the client typed a free time: as if they picked it
            await _hold(turn, _option("typed", exact, ctx))
            return
        if wanted.slots and at is None:
            turn.say("slots", **values)
            _show(turn, ctx, wanted.slots)
            await _offer_next_day(turn, ctx, query, wanted.slots)
            return
    everywhere = await find_slots(turn.conn, ctx, limit=ALL_SLOTS, **query)
    target = lost_at or at or _time(turn.get("range_from")) or turn.now
    nearest = sorted(rules.nearest(everywhere.slots, target, ctx.slots_shown), key=_start)
    waitable = lost_at is None and await _scheduled_then(turn, ctx, query, at)
    # Quick replies come after the last text, so the text that leads into the list is last.
    if lost_at is not None:
        turn.say("slot_lost" if nearest else "no_slots", **values)
    elif nearest:
        turn.say("nearest_slots_or_waitlist" if waitable else "nearest_slots", **values)
    else:
        turn.say("no_slots", **values)
        if waitable:
            turn.say("offer_waitlist")
    if nearest:
        _show(turn, ctx, nearest)
        await _offer_next_day(turn, ctx, query, nearest)
    if waitable:
        turn.offer("waitlist:join", "label_waitlist_join")
        turn.offer("waitlist:no", "label_waitlist_no")


async def _scheduled_then(
    turn: Turn, ctx: Context, query: dict[str, Any], at: datetime | None
) -> bool:
    """A waitlist is offered only for scheduled times that are taken: the typed time, else
    the wanted range (else the booking window) must have a slot in the schedule."""
    window_from, window_to = _time(turn.get("range_from")), _time(turn.get("range_to"))
    if at is not None:
        window_from, window_to = at, at + timedelta(minutes=1)
    scheduled = await scheduled_slots(
        turn.conn,
        ctx,
        resource_ids=query["resource_ids"],
        window_from=window_from,
        window_to=window_to,
        party_size=query["party_size"],
        now=turn.now,
    )
    return any(at is None or s.start == at for s in scheduled)


async def _offer_next_day(
    turn: Turn, ctx: Context, query: dict[str, Any], shown: Sequence[Slot]
) -> None:
    """The first local day after the last shown slot's day with a free slot, if any."""
    tz = ctx.time_zone
    last_day = max(s.start for s in shown).astimezone(tz).date()
    after, _ = day_range(last_day + timedelta(days=1), tz)
    later = await find_slots(turn.conn, ctx, window_from=after, limit=1, **query)
    if later.slots:
        day = later.slots[0].start.astimezone(tz).date().isoformat()
        turn.offer(f"day:{day}", "label_next_day", day=day)


def _start(slot: Slot) -> datetime:
    return slot.start


def _slot_values(ctx: Context) -> dict[str, str]:
    fee = ctx.fee
    shown = "" if fee is None else fee_text(fee.amount, fee.currency)
    return {"service": ctx.service["name"], "time_zone": ctx.time_zone.key, "fee": shown}


def _show(turn: Turn, ctx: Context, slots: Sequence[Slot]) -> None:
    """The slots grouped by resource (in order of each one's first slot), in time order."""
    tz = ctx.time_zone
    resources = list(dict.fromkeys(s.resource_id for s in slots))
    options: dict[str, dict[str, Any]] = {}
    for n, slot in enumerate(sorted(slots, key=lambda s: resources.index(s.resource_id))):
        quick_id = f"slot:{n}"
        options[quick_id] = _option(quick_id, slot, ctx)
        start_local = local_time(slot.start, tz)
        turn.offer(quick_id, "label_slot", group=slot.resource_name, start_local=start_local)
    turn.slots = list(options.values())
    turn.fee = _fee(ctx)
    turn.set(step="choose_slot", slot_options=options)


def _option(quick_id: str, slot: Slot, ctx: Context) -> dict[str, Any]:
    tz = ctx.time_zone
    return {
        "quick_reply_id": quick_id,
        "start": slot.start.astimezone(tz).isoformat(),
        "end": slot.end.astimezone(tz).isoformat(),
        "resource_id": str(slot.resource_id),
        "resource_name": slot.resource_name,
        "location_id": slot.location_id and str(slot.location_id),
    }


def _fee(ctx: Context) -> dict[str, str] | None:
    """BR-14: shown with the slots and in the summary."""
    fee = ctx.fee
    if fee is None:
        return None
    return {"amount": f"{fee.amount:.2f}", "currency": fee.currency, "kind": fee.kind}


def _time(value: str | None) -> datetime | None:
    return None if value is None else datetime.fromisoformat(value)


# --- Hold, summary, commit (Flow A 7-11, A2, A9) --------------------------------------------


async def _contact(turn: Turn) -> tuple[ClientContact, str | None]:
    query = select(Client).where(Client.id == uuid.UUID(turn.state["client_id"]))
    client = (await turn.conn.execute(query)).mappings().one()
    return ClientContact.create(client["phone_e164"], client["email"]), client["name"]


async def _hold(turn: Turn, option: dict[str, Any]) -> None:
    ctx = await service_context(turn.conn, uuid.UUID(turn.get("service_id")))
    contact, name = await _contact(turn)
    start = datetime.fromisoformat(option["start"])
    request = booking.HoldRequest(
        service_id=ctx.service["id"],
        resource_id=uuid.UUID(option["resource_id"]),
        start=start,
        party_size=turn.get("party_size"),
        contact=contact,
        client_name=name,
        created_via=turn.state["channel"],
        session_id=uuid.UUID(turn.state["session_id"]),
    )
    try:
        async with turn.conn.begin_nested():
            held = await booking.create_hold(
                turn.conn, turn.company_id, request, turn.now, turn.deps.random
            )
    except AppError as error:
        await _failed(turn, ctx, error, start)
        return
    turn.set(hold_id=str(held.appointment["id"]), hold_start=option["start"], step="confirm")
    await _summarise(turn, ctx, held.appointment, option, contact)


async def _summarise(
    turn: Turn,
    ctx: Context,
    hold: dict[str, Any],
    option: dict[str, Any],
    contact: ClientContact,
) -> None:
    tz = ctx.time_zone
    location = await _location(turn.conn, option["location_id"])
    turn.summary = {
        "service": ctx.service["name"],
        "resource": option["resource_name"],
        "start": hold["period"].lower.astimezone(tz).isoformat(),
        "end": hold["period"].upper.astimezone(tz).isoformat(),
        "time_zone": tz.key,
        "location": location,
        "fee": _fee(ctx),
        "contact": contact.phone_e164 or contact.email,
        "cancellation_cutoff_minutes": ctx.policy.cancellation_cutoff_minutes,
    }
    turn.say(
        "summary",
        service=ctx.service["name"],
        resource=option["resource_name"],
        start_local=local_time(hold["period"].lower, tz),
        time_zone=tz.key,
        location=location or "",
        fee=_slot_values(ctx)["fee"],
        contact=str(turn.summary["contact"]),
        cutoff=str(ctx.policy.cancellation_cutoff_minutes),
    )
    turn.offer("confirm", "label_confirm")
    turn.offer("change", "label_change")


async def _location(conn: AsyncConnection, location_id: str | None) -> str | None:
    if location_id is None:
        return None
    row = (
        (await conn.execute(select(Location).where(Location.id == uuid.UUID(location_id))))
        .mappings()
        .one()
    )
    return ", ".join(p for p in (row["name"], row["address"]) if p)


async def _commit(turn: Turn) -> None:
    ctx = await service_context(turn.conn, uuid.UUID(turn.get("service_id")))
    hold_id = uuid.UUID(turn.get("hold_id"))
    rescheduling = turn.get("rescheduling")
    try:
        async with turn.conn.begin_nested():
            if rescheduling:
                booked = await booking.reschedule(
                    turn.conn,
                    uuid.UUID(rescheduling),
                    uuid.UUID(turn.state["client_id"]),
                    None,
                    hold_id,
                    turn.now,
                    turn.deps.waitlist,
                    turn.deps.notices,
                )
            else:
                request = booking.CommitRequest(
                    hold_id, dict(turn.get("booking_data") or {}), preferred_channel=None
                )
                booked = await booking.commit(turn.conn, request, turn.now, turn.deps.notices)
    except AppError as error:
        turn.set(hold_id=None)
        await _failed(turn, ctx, error, _time(turn.get("hold_start")))
        return
    row, tz = booked.appointment, ctx.time_zone
    appointment = {
        "id": str(row["id"]),
        "reference_code": row["reference_code"],
        "status": row["status"],
        "start": row["period"].lower.astimezone(tz).isoformat(),
        "end": row["period"].upper.astimezone(tz).isoformat(),
        "time_zone": tz.key,
    }
    turn.say(
        "rescheduled" if rescheduling else "booked",
        reference_code=row["reference_code"],
        service=ctx.service["name"],
        start_local=local_time(row["period"].lower, tz),
        time_zone=tz.key,
    )
    turn.set(appointment=appointment, hold_id=None, step="done", status="closed")


async def _failed(turn: Turn, ctx: Context, error: AppError, start: datetime | None) -> None:
    """A2: the slot is gone (taken, hold expired, window passed) → nearest alternatives;
    other refusals are explained."""
    if error.code in LOST:
        await _offer_slots(turn, ctx, lost_at=start or turn.now)
        return
    turn.say("booking_failed", **_why(error))
    turn.set(step="intent")


def _why(error: AppError) -> dict[str, str]:
    """The company's instructions for a restricted client, else the text for the code."""
    instructions = (error.extra or {}).get("instructions")
    return {"detail": str(instructions)} if instructions else {"code": error.code}


async def _release(turn: Turn) -> None:
    hold_id = turn.get("hold_id")
    if hold_id:
        await booking.release_hold(turn.conn, uuid.UUID(hold_id), turn.now, turn.deps.waitlist)
        turn.set(hold_id=None)


# --- Waitlist (A1 → Flow D join) --------------------------------------------------------------


async def _join_waitlist(turn: Turn) -> None:
    ctx = await service_context(turn.conn, uuid.UUID(turn.get("service_id")))
    contact, name = await _contact(turn)
    wanted_from = _time(turn.get("range_from")) or turn.now
    wanted_to = _time(turn.get("range_to")) or turn.now + timedelta(
        days=ctx.policy.max_horizon_days
    )
    resource_id = turn.get("resource_id")
    request = waitlist.JoinRequest(
        service_id=ctx.service["id"],
        resource_id=uuid.UUID(resource_id) if resource_id else None,
        wanted_from=wanted_from,
        wanted_to=wanted_to,
        contact=contact,
        client_name=name,
        party_size=turn.get("party_size"),
        booking_data=dict(turn.get("booking_data") or {}),
    )
    try:
        async with turn.conn.begin_nested():
            await waitlist.join(turn.conn, turn.company_id, request, turn.now, turn.deps.notices)
    except AppError as error:
        turn.say("waitlist_failed", **_why(error))
        turn.set(step="intent")
        return
    tz = ctx.time_zone
    turn.say(
        "waitlist_joined",
        service=ctx.service["name"],
        from_local=local_time(wanted_from, tz),
        until_local=local_time(wanted_to, tz),
        time_zone=tz.key,
    )
    turn.set(step="done", status="closed")


# --- Existing appointment (A7 → keep, Flow C reschedule, or book another) ---------------------


async def _active_appointment(turn: Turn, service_id: uuid.UUID) -> dict[str, Any] | None:
    """The client's next `booked`/`confirmed` appointment of the service not yet over."""
    query = (
        select(Appointment)
        .where(
            Appointment.client_id == uuid.UUID(turn.state["client_id"]),
            Appointment.service_id == service_id,
            Appointment.status.in_(rules.COUNTED_STATUSES),
            func.upper(Appointment.period) > turn.now,
        )
        .order_by(Appointment.period)
        .limit(1)
    )
    row = (await turn.conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def _show_existing(turn: Turn, ctx: Context) -> bool:
    """Only to a verified client (BR-07), once per service and not while rescheduling."""
    service_id = str(ctx.service["id"])
    checked = list(turn.get("existing_checked") or [])
    if not turn.state.get("verified") or turn.get("rescheduling") or service_id in checked:
        return False
    existing = await _active_appointment(turn, ctx.service["id"])
    turn.set(existing_checked=[*checked, service_id])
    if existing is None:
        return False
    tz = ctx.time_zone
    turn.say(
        "existing",
        service=ctx.service["name"],
        start_local=local_time(existing["period"].lower, tz),
        time_zone=tz.key,
        reference_code=existing["reference_code"],
    )
    turn.offer("existing:keep", "label_keep")
    turn.offer("existing:reschedule", "label_reschedule")
    turn.offer("existing:another", "label_another")
    turn.set(step="existing")
    return True


async def _on_existing(turn: Turn, choice: str) -> None:
    if choice == "another":
        await _advance(turn)
        return
    ctx = await service_context(turn.conn, uuid.UUID(turn.get("service_id")))
    existing = await _active_appointment(turn, ctx.service["id"])
    if existing is None:  # changed meanwhile: book as usual
        await _advance(turn)
        return
    if choice == "keep":
        turn.say("existing_kept", reference_code=existing["reference_code"])
        turn.set(step="done", status="closed")
        return
    try:
        await booking.check_cutoff(turn.conn, ctx, existing, "reschedule", turn.now)
    except CommittedRejection:  # BR-11: the inbox item stays
        turn.say("past_cutoff")
        turn.set(step="intent")
        return
    turn.set(
        rescheduling=str(existing["id"]),
        resource_id=str(existing["resource_id"]),  # Flow C: the same resource by default
        resource_chosen=True,
        booking_data=dict(existing["booking_data"] or {}),
        party_size=existing["party_size"],
    )
    await _offer_slots(turn, ctx)
