"""Inbound WhatsApp/SMS replies (SPEC 10.2 Inbound, Flow B 3): matched to a reminder thread.

The phone's threads are found without tenant context (`inbound_reply_threads`); the company
of the latest reminder wins (one Twilio sender serves every company). A reference code in
the reply or its button picks the appointment; otherwise exactly one thread must remain,
else the client is asked which. The reply is then handled in that company's tenant context
with the client as actor. Messages without a thread start a session in Phase 8.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.engine import RowMapping

from appointments.db.database import Database
from appointments.db.tenancy import Actor
from appointments.domain.notifications import Route
from appointments.domain.replies import parse_reply
from appointments.domain.templates import local_time
from appointments.ports.chat_model import ChatModelFactory
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import notifications, reminder_replies
from appointments.services.notices import Notices
from appointments.services.reminder_replies import InboundReply, ReplyDeps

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


@dataclass(frozen=True)
class RouteOutcome:
    result: str  # a reminder_replies result, or `no_thread` / `which_asked`
    appointment_id: uuid.UUID | None = None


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
