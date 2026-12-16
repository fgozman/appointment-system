"""Inbound WhatsApp/SMS (SPEC 10.2 Inbound): reminder replies (Flow B 3), waitlist offer
replies (Flow D 5-6) and conversations (Flow A).

`route_message` decides, in order: a button payload answers its reminder or offer; an open
session of the phone on that channel continues; a reminder thread takes the reply; a clear
accept/decline answers the phone's latest open offer; anything else starts a session in the
company where the phone is a known client with the latest activity (unknown phones are
ignored). Lookups run before tenant context through `SECURITY DEFINER` functions (0009,
0014); the work then runs in that company's tenant context with the client as actor.

Reminder threads: the company of the latest reminder wins (one Twilio sender serves every
company). A reference code in the reply or its button picks the appointment; otherwise
exactly one thread must remain, else the client is asked which.
"""

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.engine import RowMapping

from appointments.conversation import texts
from appointments.db.database import Database
from appointments.db.tenancy import Actor
from appointments.domain.clients import ClientContact
from appointments.domain.notifications import Route
from appointments.domain.replies import OfferChoice, parse_offer_reply, parse_reply
from appointments.domain.templates import local_time
from appointments.errors import AppError
from appointments.ports.chat_model import ChatModelFactory
from appointments.ports.messaging import DeliveryError, MessagingPort
from appointments.ports.random import RandomSource
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import notifications, reminder_replies, waitlist
from appointments.services.notices import Notices
from appointments.services.reminder_replies import InboundReply, ReplyDeps
from appointments.services.sessions import Conversations, StartRequest, TurnResult

log = logging.getLogger(__name__)
REFERENCE = re.compile(r"\bAPT-[2-9A-HJ-NP-Z]{6}\b", re.IGNORECASE)
# Threads of appointments that started up to a day ago are still matched, so a late reply
# is recognised as late (T-P5-11) instead of starting a conversation.
THREAD_WINDOW = timedelta(days=1)


@dataclass(frozen=True)
class InboundMessage:
    channel: Literal["whatsapp", "sms"]
    from_phone: str
    text: str | None
    button_payload: str | None


@dataclass(frozen=True)
class RouteDeps:
    notices: Notices
    waitlist: CapacityFreedHook
    chat_models: ChatModelFactory
    conversations: Conversations | None = None  # None: reminder replies only
    messaging: MessagingPort | None = None
    random: RandomSource | None = None


@dataclass(frozen=True)
class RouteOutcome:
    result: str  # a reminder_replies result, or `no_thread` / `which_asked`
    appointment_id: uuid.UUID | None = None


async def route_message(
    database: Database, message: InboundMessage, now: datetime, deps: RouteDeps
) -> RouteOutcome:
    offer_reply = parse_offer_reply(message.text, message.button_payload)
    if message.button_payload:
        if offer_reply is not None:
            return await _answer_offer(database, message, offer_reply, now, deps)
        return await route_reply(database, message, now, deps)
    continued = await _continue_session(database, message, deps)
    if continued is not None:
        return continued
    replied = await route_reply(database, message, now, deps)
    if replied.result != "no_thread":
        return replied
    if offer_reply is not None:
        answered = await _answer_offer(database, message, offer_reply, now, deps)
        if answered.result != "no_offer":
            return answered
    return await _start_session(database, message, deps)


async def route_reply(
    database: Database, message: InboundMessage, now: datetime, deps: RouteDeps
) -> RouteOutcome:
    async with database.auth() as conn:
        found = await conn.execute(
            text("SELECT * FROM inbound_reply_threads(:phone, :since)"),
            {"phone": message.from_phone, "since": now - THREAD_WINDOW},
        )
        rows = list(found.mappings())
    if not rows:
        return RouteOutcome("no_thread")
    latest = max(rows, key=lambda r: r["reminded_at"])
    threads = [r for r in rows if r["company_id"] == latest["company_id"]]
    reference = _reference(message)
    chosen = [t for t in threads if reference is None or t["reference_code"] == reference]
    actor = Actor("client", str(latest["client_id"]), message.channel)
    async with database.tenant(latest["company_id"], actor) as conn:
        if len(chosen) != 1:
            await _ask_which(conn, threads, message, now)
            return RouteOutcome("which_asked")
        thread = chosen[0]
        reply = InboundReply(
            message.channel,
            message.from_phone,
            REFERENCE.sub("", message.text or "").strip() or None,
            message.button_payload,
        )
        outcome = await reminder_replies.handle_reply(
            conn,
            thread["appointment_id"],
            reply,
            now,
            ReplyDeps(deps.notices, deps.waitlist, deps.chat_models),
            thread["notification_id"],
        )
    return RouteOutcome(outcome.result, thread["appointment_id"])


def _reference(message: InboundMessage) -> str | None:
    parsed = parse_reply(None, message.button_payload)
    if parsed.reference_code:
        return parsed.reference_code.upper()
    found = REFERENCE.search(message.text or "")
    return found.group(0).upper() if found else None


async def _ask_which(
    conn: Any, threads: list[RowMapping], message: InboundMessage, now: datetime
) -> None:
    company = await notifications.company_row(conn, threads[0]["company_id"])
    tz = ZoneInfo(company["time_zone"])
    listed = ", ".join(
        f"{t['reference_code']} ({local_time(t['starts_at'], tz)})"
        for t in sorted(threads, key=lambda t: t["starts_at"])
    )
    values = {"company": company["name"], "appointments": listed, "time_zone": tz.key}
    await notifications.reply_to_client(
        conn,
        threads[0]["client_id"],
        Route(message.channel, message.from_phone),
        notifications.Message("which_appointment", values),
        now,
    )


# --- Conversations (Flow A over WhatsApp/SMS) ------------------------------------------------


async def _continue_session(
    database: Database, message: InboundMessage, deps: RouteDeps
) -> RouteOutcome | None:
    async with database.auth() as conn:
        found = await conn.execute(
            text("SELECT * FROM inbound_open_session(:phone, CAST(:channel AS channel))"),
            {"phone": message.from_phone, "channel": message.channel},
        )
        row = found.mappings().first()
    if row is None or deps.conversations is None:
        return None
    try:
        turn = await deps.conversations.message(
            row["company_id"], row["session_id"], message.text or "", None
        )
    except AppError as error:
        if error.code == "session_busy":  # the running turn answers; this message is dropped
            log.info(
                "inbound message while the session is busy",
                extra={"session_id": str(row["session_id"])},
            )
            return RouteOutcome("session_busy")
        if error.code != "session_closed":  # idle: expired now; a new session starts
            raise
        return None
    await _send_turn(message, turn, deps)
    return RouteOutcome("session_continued")


async def _start_session(
    database: Database, message: InboundMessage, deps: RouteDeps
) -> RouteOutcome:
    async with database.auth() as conn:
        found = await conn.execute(
            text("SELECT * FROM inbound_client_company(:phone)"), {"phone": message.from_phone}
        )
        row = found.mappings().first()
    if row is None or deps.conversations is None or not message.text:
        log.info("inbound message without a company", extra={"channel": message.channel})
        return RouteOutcome("ignored")
    request = StartRequest(
        channel=message.channel,
        contact=ClientContact.create(message.from_phone, None),
        client_name=None,
        first_message=message.text,
        verified=True,  # BR-07: the client's own number
    )
    try:
        turn = await deps.conversations.start(row["company_id"], request)
    except AppError as error:  # e.g. client_restricted
        log.info("inbound session refused", extra={"code": error.code})
        return RouteOutcome("refused")
    await _send_turn(message, turn, deps)
    return RouteOutcome("session_started")


def turn_text(turn: TurnResult) -> str:
    """The turn's messages, then its quick replies numbered (answered with the number);
    grouped ones (slots) under their group's name, given once."""
    body = "\n\n".join(turn.texts)
    lines: list[str] = []
    group: str | None = None
    for n, q in enumerate(turn.state.get("labels", []), 1):
        if n == 1 or q.get("group") != group:
            group = q.get("group")
            lines += [""] + ([group] if group else [])
        lines.append(f"{n}. {q['label']}")
    return body + "\n" + "\n".join(lines) if lines else body


async def _send_turn(message: InboundMessage, turn: TurnResult, deps: RouteDeps) -> None:
    await _send(message, turn_text(turn), deps)


async def _send(message: InboundMessage, body: str, deps: RouteDeps) -> None:
    """Back on the channel the client wrote from (BR-12: their conversation)."""
    if deps.messaging is None or not body:
        return
    try:
        if message.channel == "whatsapp":
            await deps.messaging.send_whatsapp_text(message.from_phone, body)
        else:
            await deps.messaging.send_sms(message.from_phone, body)
    except DeliveryError:
        log.warning("conversation reply not delivered", extra={"channel": message.channel})


# --- Waitlist offer replies (Flow D 5-6) ------------------------------------------------------


async def _answer_offer(
    database: Database,
    message: InboundMessage,
    reply: tuple[OfferChoice, str | None],
    now: datetime,
    deps: RouteDeps,
) -> RouteOutcome:
    choice, offer_id = reply
    if deps.random is None:  # reminder routing only
        return RouteOutcome("no_offer")
    random = deps.random
    async with database.auth() as conn:
        found = await conn.execute(
            text("SELECT * FROM inbound_open_offers(:phone)"), {"phone": message.from_phone}
        )
        offers = list(found.mappings())
    chosen = [o for o in offers if offer_id is None or str(o["offer_id"]) == offer_id]
    if not chosen:
        if offer_id is not None and deps.messaging is not None:
            await _send(message, texts.render("offer_gone", {}, texts.DEFAULT_LANGUAGE), deps)
        return RouteOutcome("no_offer")
    offer = chosen[0]  # the latest
    actor = Actor("client", str(offer["client_id"]), message.channel)
    rejection: AppError | None = None
    async with database.tenant(offer["company_id"], actor) as conn:
        language = await _client_language(conn, offer["client_id"])
        try:
            async with conn.begin_nested():
                if choice == "accept":
                    await waitlist.accept(conn, offer["offer_id"], now, deps.notices, random)
                else:
                    await waitlist.decline(conn, offer["offer_id"], now, deps.notices)
        except AppError as error:
            rejection = error
    if rejection is not None:
        key = "offer_gone" if rejection.status == 409 else "booking_failed"
        await _send(message, texts.render(key, {"code": rejection.code}, language), deps)
        return RouteOutcome("offer_refused")
    if choice == "decline":
        await _send(message, texts.render("offer_declined", {}, language), deps)
    return RouteOutcome("offer_accepted" if choice == "accept" else "offer_declined")


async def _client_language(conn: Any, client_id: uuid.UUID) -> str:
    client = await notifications.client_row(conn, client_id)
    company = await notifications.company_row(conn, client["company_id"])
    return str(client["language"] or company["default_language"])
