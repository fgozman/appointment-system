"""Notification outbox (SPEC 9): queue, send with fallback, status updates.

Queuing happens inside the transaction that caused the message; the worker sends due rows
(`FOR UPDATE SKIP LOCKED`, one per transaction). A failed send, or a later `failed` status,
queues the next channel of the row's fallback. Contacts and content are never logged.
"""

import logging
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import insert, select, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Client, ClientConsent, Company, MessageTemplate, Notification
from appointments.domain import templates
from appointments.domain.companies import may_send_messages
from appointments.domain.notifications import Route, routes
from appointments.observability import metrics
from appointments.ports.email import EmailPort
from appointments.ports.messaging import DeliveryError, MessagingPort

log = logging.getLogger(__name__)

# Provider statuses (Twilio, Brevo) → notification status; `read` counts as delivered.
STATUS_MAP = {
    "sent": "sent",
    "delivered": "delivered",
    "read": "delivered",
    "failed": "failed",
    "undelivered": "failed",
}


@dataclass(frozen=True)
class Message:
    key: str
    values: Mapping[str, str]
    sensitive: bool = False
    appointment_id: uuid.UUID | None = None
    waitlist_offer_id: uuid.UUID | None = None
    detail: Mapping[str, str] = field(default_factory=dict)  # ids for logs only


async def company_row(conn: AsyncConnection, company_id: uuid.UUID) -> dict[str, Any]:
    """By id: the worker's `app_jobs` role bypasses RLS, so never rely on it here."""
    query = select(Company).where(Company.id == company_id)
    return dict((await conn.execute(query)).mappings().one())


async def client_row(conn: AsyncConnection, client_id: uuid.UUID) -> dict[str, Any]:
    query = select(Client).where(Client.id == client_id)
    return dict((await conn.execute(query)).mappings().one())


async def consents(conn: AsyncConnection, client_id: uuid.UUID) -> dict[str, bool]:
    """The latest record per channel wins (`client_consents` is append-only)."""
    query = (
        select(ClientConsent.channel, ClientConsent.granted)
        .where(ClientConsent.client_id == client_id)
        .ext(distinct_on(ClientConsent.channel))
        .order_by(ClientConsent.channel, ClientConsent.recorded_at.desc(), ClientConsent.id)
    )
    return {row.channel: row.granted for row in await conn.execute(query)}


async def record_consents(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    client_id: uuid.UUID,
    channels: Sequence[str],
    source: str,
    now: datetime,
) -> None:
    for channel in channels:
        await conn.execute(
            insert(ClientConsent).values(
                company_id=company_id,
                client_id=client_id,
                channel=channel,
                granted=True,
                source=source,
                recorded_at=now,
            )
        )


# Sent in the company's fallback order, not to the preferred channel first (SPEC 9 table).
FALLBACK_ORDER_KEYS = frozenset({"reminder", "waitlist_offer", "waitlist_offer_taken"})


async def client_routes(conn: AsyncConnection, client_id: uuid.UUID, key: str) -> list[Route]:
    """Preferred channel (except for `FALLBACK_ORDER_KEYS`), then the company fallback
    order, each needing consent and a contact (BR-12)."""
    client = await client_row(conn, client_id)
    company = await company_row(conn, client["company_id"])
    preferred = None if key in FALLBACK_ORDER_KEYS else client["preferred_channel"]
    return routes(
        preferred,
        company["notification_fallback"],
        await consents(conn, client_id),
        client["phone_e164"],
        client["email"],
    )


async def notify_client(
    conn: AsyncConnection,
    client_id: uuid.UUID,
    message: Message,
    now: datetime,
    send_after: datetime | None = None,
) -> uuid.UUID | None:
    """On the routes of `client_routes`; none found: nothing is queued and the fact is
    logged. `send_after` delays the send (default: now)."""
    client = await client_row(conn, client_id)
    company = await company_row(conn, client["company_id"])
    found = await client_routes(conn, client_id, message.key)
    if not found:
        log.info(
            "notification not sent: no channel with consent",
            extra={"template_key": message.key, **message.detail},
        )
        return None
    language = client["language"] or company["default_language"]
    return await queue(
        conn, company["id"], client_id, found, message, language, now, send_after or now
    )


async def reply_to_client(
    conn: AsyncConnection, client_id: uuid.UUID, route: Route, message: Message, now: datetime
) -> uuid.UUID:
    """A transactional reply on the channel the client wrote from (BR-12: consented)."""
    client = await client_row(conn, client_id)
    company = await company_row(conn, client["company_id"])
    language = client["language"] or company["default_language"]
    return await queue(conn, company["id"], client_id, [route], message, language, now)


async def queue(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    client_id: uuid.UUID | None,
    found: Sequence[Route],
    message: Message,
    language: str,
    now: datetime,
    send_after: datetime | None = None,
) -> uuid.UUID:
    first, *rest = found
    result = await conn.execute(
        insert(Notification)
        .values(
            company_id=company_id,
            client_id=client_id,
            appointment_id=message.appointment_id,
            waitlist_offer_id=message.waitlist_offer_id,
            template_key=message.key,
            channel=first.channel,
            language=language,
            recipient=first.to,
            variables=dict(message.values),
            fallback=[{"channel": r.channel, "to": r.to} for r in rest],
            sensitive=message.sensitive,
            send_after=send_after or now,
            created_at=now,
            updated_at=now,
        )
        .returning(Notification.id)
    )
    notification_id: uuid.UUID = result.scalar_one()
    return notification_id


# --- Sending (worker) -----------------------------------------------------------------------


async def claim_due(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    query = (
        select(Notification)
        .where(
            Notification.status == "queued",
            Notification.send_after <= now,
            Notification.id.not_in(skip),
        )
        .order_by(Notification.send_after, Notification.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def find_template(
    conn: AsyncConnection, company: Mapping[str, Any], key: str, channel: str, language: str
) -> templates.Template:
    """The client's language, then the company default, then the built-in default."""
    languages = [language, company["default_language"]]
    query = select(MessageTemplate).where(
        MessageTemplate.company_id == company["id"],
        MessageTemplate.key == key,
        MessageTemplate.channel == channel,
        MessageTemplate.language.in_(languages),
        MessageTemplate.approved.is_(True),
    )
    found = {r["language"]: r for r in (await conn.execute(query)).mappings()}
    for candidate in languages:
        row = found.get(candidate)
        if row is not None:
            return templates.Template(row["subject"], row["body"], row["whatsapp_template_name"])
    return templates.default_template(key, channel)


async def send(
    conn: AsyncConnection,
    row: Mapping[str, Any],
    now: datetime,
    messaging: MessagingPort,
    email: EmailPort,
) -> str:
    """Sends one claimed row; returns its new status."""
    company = await company_row(conn, row["company_id"])
    if not may_send_messages(company["status"]):
        await _set(conn, row["id"], now, status="skipped")
        return "skipped"
    language = row["language"] or company["default_language"]
    template = await find_template(conn, company, row["template_key"], row["channel"], language)
    rendered = templates.render(
        template,
        row["variables"],
        key=row["template_key"],
        channel=row["channel"],
        language=language,
        sensitive=row["sensitive"],
    )
    try:
        provider_id = await _deliver(row["channel"], row["recipient"], rendered, messaging, email)
    except DeliveryError:
        log.warning(
            "notification send failed",
            extra={"notification_id": str(row["id"]), "channel": row["channel"]},
        )
        await _set(conn, row["id"], now, status="failed", error="send failed")
        await _fall_back(conn, row, now)
        metrics.NOTIFICATIONS.inc(channel=row["channel"], status="failed")
        return "failed"
    await _set(conn, row["id"], now, status="sent", provider_message_id=provider_id, sent_at=now)
    metrics.NOTIFICATIONS.inc(channel=row["channel"], status="sent")
    return "sent"


async def _deliver(
    channel: str,
    to: str,
    rendered: templates.Rendered,
    messaging: MessagingPort,
    email: EmailPort,
) -> str:
    if channel == "whatsapp":
        name = rendered.whatsapp_template_name or ""
        return await messaging.send_whatsapp(to, name, rendered.variables)
    if channel == "sms":
        return await messaging.send_sms(to, rendered.body)
    return await email.send(to, rendered.subject or "", rendered.body)


async def _set(
    conn: AsyncConnection, notification_id: uuid.UUID, now: datetime, **values: Any
) -> None:
    await conn.execute(
        update(Notification)
        .where(Notification.id == notification_id)
        .values(**values, updated_at=now)
    )


async def _fall_back(conn: AsyncConnection, row: Mapping[str, Any], now: datetime) -> None:
    """Queue the next channel of the row's fallback, if any is left."""
    remaining = [Route(r["channel"], r["to"]) for r in row["fallback"]]
    if not remaining:
        return
    message = Message(
        row["template_key"],
        row["variables"],
        row["sensitive"],
        row["appointment_id"],
        row["waitlist_offer_id"],
    )
    await queue(conn, row["company_id"], row["client_id"], remaining, message, row["language"], now)


async def apply_status(
    conn: AsyncConnection, provider_message_id: str, provider_status: str, now: datetime
) -> None:
    """Status callback: `sent` rows become `delivered` or `failed`; a failure falls back
    once. Unknown ids and statuses are ignored."""
    status = STATUS_MAP.get(provider_status)
    query = (
        select(Notification)
        .where(Notification.provider_message_id == provider_message_id)
        .with_for_update()
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    if row is None or status is None or row["status"] != "sent" or status == "sent":
        return
    await _set(
        conn, row["id"], now, status=status, error="delivery failed" if status == "failed" else None
    )
    metrics.NOTIFICATIONS.inc(channel=row["channel"], status=status)
    if status == "failed":
        await _fall_back(conn, dict(row), now)
