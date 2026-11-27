"""Replies to reminders (Flow B 3-6). The appointment has already been matched to the
reply's thread; a reply from the client's own number counts as verified (BR-07).

Confirm → `confirmed` and `confirmation_received`; cancel → Flow C cancel (cutoff applies;
past it the client is told `past_cutoff` and staff get an inbox item); reschedule → the
reschedule link (`reschedule_requested`; the conversation flow arrives in Phase 8).
Every reply goes back on the channel the client wrote from (BR-12: transactional reply).
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.conversation.classify_reply import classify_reply
from appointments.db.models import Appointment, Client
from appointments.domain.notifications import Route
from appointments.domain.replies import ReplyChoice, parse_reply
from appointments.errors import AppError, CommittedRejection
from appointments.ports.chat_model import ChatModelFactory
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import booking
from appointments.services.notices import Notices

ReplyResult = Literal[
    "confirmed",
    "cancelled",
    "past_cutoff",
    "reschedule_offered",
    "unclear",
    "not_verified",
    "not_applicable",
]


@dataclass(frozen=True)
class InboundReply:
    channel: str  # whatsapp or sms
    from_phone: str
    text: str | None
    button_payload: str | None


@dataclass(frozen=True)
class ReplyDeps:
    notices: Notices
    waitlist: CapacityFreedHook
    chat_models: ChatModelFactory


@dataclass(frozen=True)
class ReplyOutcome:
    choice: ReplyChoice | None
    result: ReplyResult


async def handle_reply(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    reply: InboundReply,
    now: datetime,
    deps: ReplyDeps,
) -> ReplyOutcome:
    appointment = await _appointment(conn, appointment_id)
    client_id = appointment["client_id"]
    phone = await conn.scalar(select(Client.phone_e164).where(Client.id == client_id))
    if phone is None or phone != reply.from_phone:
        return ReplyOutcome(None, "not_verified")
    parsed = parse_reply(reply.text, reply.button_payload)
    choice = parsed.choice
    if choice is None and parsed.free_text:
        choice = await classify_reply(deps.chat_models, appointment["company_id"], parsed.free_text)
    if choice is None:
        return ReplyOutcome(None, "unclear")
    route = Route(reply.channel, reply.from_phone)
    result = await _act(conn, choice, appointment, route, now, deps)
    return ReplyOutcome(choice, result)


async def _appointment(conn: AsyncConnection, appointment_id: uuid.UUID) -> dict[str, Any]:
    query = select(Appointment).where(Appointment.id == appointment_id)
    return dict((await conn.execute(query)).mappings().one())


async def _act(
    conn: AsyncConnection,
    choice: ReplyChoice,
    appointment: dict[str, Any],
    route: Route,
    now: datetime,
    deps: ReplyDeps,
) -> ReplyResult:
    client_id = appointment["client_id"]
    if choice == "reschedule":
        await deps.notices.reply(conn, "reschedule_requested", appointment, route, now)
        return "reschedule_offered"
    try:
        if choice == "confirm":
            if appointment["status"] == "booked":
                found = await booking.confirm(conn, appointment["id"], client_id, None, now)
                appointment = found.appointment
            elif appointment["status"] != "confirmed":
                return "not_applicable"
            await deps.notices.reply(conn, "confirmation_received", appointment, route, now)
            return "confirmed"
        await booking.cancel(
            conn,
            appointment["id"],
            client_id,
            None,
            now,
            deps.waitlist,
            deps.notices,
            reply_route=route,
        )
        return "cancelled"
    except CommittedRejection as rejection:
        if rejection.code != "past_cutoff":
            raise
        await deps.notices.reply(conn, "past_cutoff", appointment, route, now)
        return "past_cutoff"
    except AppError as error:
        if error.code != "invalid_transition":
            raise
        return "not_applicable"
