"""GDPR export and erasure of one client (SPEC 14, 10.2 Admin), also used by the retention
job for inactive clients.

Erasure runs at once and is final: active holds are released and future appointments
cancelled (staff cancel, nothing sent to the client); every appointment of the client is
anonymised (client link, booking data, payment reference and session removed; status and
times stay for the company's history); waitlist entries are withdrawn then deleted with
their offers; sessions with their transcripts and conversation checkpoints, notifications
to the client or naming them, stored idempotent responses naming them, and delivered
webhook payloads naming them are deleted; inbox items lose the client and their summary;
the client row goes (consents, verifications and client tokens with it). A `client_erasures`
row keeps the result, so a repeated erasure answers it again.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Text, and_, cast, delete, func, insert, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import (
    Appointment,
    AppointmentEvent,
    Client,
    ClientConsent,
    ClientErasure,
    ClientVerification,
    IdempotencyKey,
    InboxItem,
    Message,
    Notification,
    Reminder,
    Resource,
    Service,
    Session,
    WaitlistEntry,
    WaitlistOffer,
    WebhookDelivery,
)
from appointments.db.tenancy import Actor
from appointments.errors import not_found
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import booking, waitlist
from appointments.services.notices import Notices

ERASED_SUMMARY = "[client data erased]"
ACTIVE = ("held", "booked", "confirmed")
CHECKPOINT_TABLES = ("checkpoint_writes", "checkpoint_blobs", "checkpoints")


# --- Export ----------------------------------------------------------------------------------


async def export(conn: AsyncConnection, client_id: uuid.UUID, now: datetime) -> dict[str, Any]:
    client = await _client(conn, client_id)
    if client is None:
        raise not_found()
    return {
        "exported_at": now,
        "client": {**client, "phone": client["phone_e164"]},
        "consents": await _all(
            conn,
            select(ClientConsent).where(ClientConsent.client_id == client_id),
            ClientConsent.recorded_at,
        ),
        "verifications": await _all(
            conn,
            select(
                ClientVerification.id,
                ClientVerification.channel,
                ClientVerification.attempts,
                ClientVerification.expires_at,
                ClientVerification.verified_at,
                ClientVerification.created_at,
            ).where(ClientVerification.client_id == client_id),
            ClientVerification.created_at,
        ),
        "appointments": await _appointments(conn, client_id),
        "waitlist_entries": await _waitlist_entries(conn, client_id),
        "sessions": await _sessions(conn, client_id),
        "notifications": await _all(
            conn,
            select(Notification).where(_notification_of(client)),
            Notification.created_at,
        ),
        "inbox_items": await _all(
            conn, select(InboxItem).where(InboxItem.client_id == client_id), InboxItem.created_at
        ),
    }


async def _client(conn: AsyncConnection, client_id: uuid.UUID) -> dict[str, Any] | None:
    row = (await conn.execute(select(Client).where(Client.id == client_id))).mappings().first()
    return None if row is None else dict(row)


async def _all(conn: AsyncConnection, query: Any, order: Any) -> list[dict[str, Any]]:
    rows = await conn.execute(query.order_by(order))
    return [dict(row) for row in rows.mappings()]


async def _appointments(conn: AsyncConnection, client_id: uuid.UUID) -> list[dict[str, Any]]:
    query = (
        select(
            Appointment,
            Service.name.label("service_name"),
            Resource.name.label("resource_name"),
        )
        .join(Service, Service.id == Appointment.service_id)
        .join(Resource, Resource.id == Appointment.resource_id)
        .where(Appointment.client_id == client_id)
    )
    appointments = await _all(conn, query, Appointment.period)
    for row in appointments:
        row["start"], row["end"] = row["period"].lower, row["period"].upper
        row["events"] = await _all(
            conn,
            select(AppointmentEvent).where(AppointmentEvent.appointment_id == row["id"]),
            AppointmentEvent.created_at,
        )
        row["reminders"] = await _all(
            conn, select(Reminder).where(Reminder.appointment_id == row["id"]), Reminder.send_at
        )
    return appointments


async def _waitlist_entries(conn: AsyncConnection, client_id: uuid.UUID) -> list[dict[str, Any]]:
    entries = await _all(
        conn,
        select(WaitlistEntry).where(WaitlistEntry.client_id == client_id),
        WaitlistEntry.joined_at,
    )
    for entry in entries:
        entry["from"], entry["to"] = entry["wanted"].lower, entry["wanted"].upper
        offers = await _all(
            conn,
            select(WaitlistOffer).where(WaitlistOffer.entry_id == entry["id"]),
            WaitlistOffer.offered_at,
        )
        for offer in offers:
            offer["start"], offer["end"] = offer["period"].lower, offer["period"].upper
        entry["offers"] = offers
    return entries


async def _sessions(conn: AsyncConnection, client_id: uuid.UUID) -> list[dict[str, Any]]:
    sessions = await _all(
        conn, select(Session).where(Session.client_id == client_id), Session.started_at
    )
    for session in sessions:
        session["messages"] = await _all(
            conn,
            select(Message).where(Message.session_id == session["id"]),
            Message.seq,
        )
    return sessions


def _notification_of(client: dict[str, Any]) -> Any:
    """Messages to the client, and staff alerts quoting their contact, in the client's
    company only (the retention job runs without RLS)."""
    contacts = [c for c in (client["phone_e164"], client["email"]) if c]
    variables = cast(Notification.variables, Text)
    return and_(
        Notification.company_id == client["company_id"],
        or_(
            Notification.client_id == client["id"],
            Notification.recipient.in_(contacts),
            *(func.strpos(variables, contact) > 0 for contact in contacts),
        ),
    )


# --- Erasure ---------------------------------------------------------------------------------


async def erase(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    client_id: uuid.UUID,
    actor: Actor,
    now: datetime,
    hook: CapacityFreedHook,
    notices: Notices,
) -> dict[str, Any]:
    locked = select(Client).where(Client.id == client_id).with_for_update()
    row = (await conn.execute(locked)).mappings().first()
    if row is None:
        done = await conn.scalar(
            select(ClientErasure.result).where(ClientErasure.client_id == client_id)
        )
        if done is None:
            raise not_found()
        return dict(done)
    client = dict(row)
    result: dict[str, Any] = {"client_id": str(client_id), "erased_at": now.isoformat()}
    result |= await _release_active(conn, client_id, now, hook, notices)
    result["waitlist_entries_deleted"] = await _delete_waitlist(conn, client_id, now, notices)
    sessions = await _session_ids(conn, client_id)
    appointments = await _appointment_ids(conn, client_id)
    result["appointments_anonymised"] = await anonymise(
        conn, Appointment.client_id == client_id, now
    )
    await _clear_inbox(conn, client_id, appointments, sessions)
    result["sessions_deleted"] = await _delete_sessions(conn, sessions)
    result["notifications_deleted"] = await _affected(
        conn, delete(Notification).where(_notification_of(client))
    )
    await _forget_responses(conn, client_id)
    await conn.execute(delete(Client).where(Client.id == client_id))
    await conn.execute(
        insert(ClientErasure).values(
            company_id=company_id,
            client_id=client_id,
            erased_at=now,
            actor_type=actor.type,
            actor_id=actor.id,
            result=result,
        )
    )
    return result


async def _release_active(
    conn: AsyncConnection,
    client_id: uuid.UUID,
    now: datetime,
    hook: CapacityFreedHook,
    notices: Notices,
) -> dict[str, int]:
    active = await conn.execute(
        select(Appointment.id, Appointment.status, Appointment.period).where(
            Appointment.client_id == client_id, Appointment.status.in_(ACTIVE)
        )
    )
    released = cancelled = 0
    for appointment in active.all():
        if appointment.status == "held":
            await booking.release_hold(conn, appointment.id, now, hook)
            released += 1
        elif appointment.period.lower > now:
            await booking.cancel(conn, appointment.id, None, None, now, hook, notices)
            cancelled += 1
    return {"holds_released": released, "appointments_cancelled": cancelled}


async def _delete_waitlist(
    conn: AsyncConnection, client_id: uuid.UUID, now: datetime, notices: Notices
) -> int:
    entries = await conn.scalars(
        select(WaitlistEntry.id).where(WaitlistEntry.client_id == client_id)
    )
    entry_ids = list(entries.all())
    active = await conn.scalars(
        select(WaitlistEntry.id).where(
            WaitlistEntry.id.in_(entry_ids), WaitlistEntry.status.in_(("waiting", "offered"))
        )
    )
    for entry_id in active.all():
        await waitlist.withdraw(conn, entry_id, None, now, notices)
    offers = select(WaitlistOffer.id).where(WaitlistOffer.entry_id.in_(entry_ids))
    await conn.execute(delete(Notification).where(Notification.waitlist_offer_id.in_(offers)))
    await conn.execute(delete(WaitlistOffer).where(WaitlistOffer.entry_id.in_(entry_ids)))
    return await _affected(conn, delete(WaitlistEntry).where(WaitlistEntry.id.in_(entry_ids)))


async def _session_ids(conn: AsyncConnection, client_id: uuid.UUID) -> list[uuid.UUID]:
    found = await conn.scalars(select(Session.id).where(Session.client_id == client_id))
    return list(found.all())


async def _appointment_ids(conn: AsyncConnection, client_id: uuid.UUID) -> list[uuid.UUID]:
    found = await conn.scalars(select(Appointment.id).where(Appointment.client_id == client_id))
    return list(found.all())


async def anonymise(conn: AsyncConnection, condition: Any, now: datetime) -> int:
    """Client link, booking data, payment reference and session removed; history kept."""
    return await _affected(
        conn,
        update(Appointment)
        .where(condition, Appointment.anonymised_at.is_(None))
        .values(
            client_id=None,
            booking_data={},
            payment_reference=None,
            session_id=None,
            anonymised_at=now,
            version=Appointment.version + 1,
            updated_at=now,
        ),
    )


async def _clear_inbox(
    conn: AsyncConnection,
    client_id: uuid.UUID,
    appointments: list[uuid.UUID],
    sessions: list[uuid.UUID],
) -> None:
    await conn.execute(
        update(InboxItem)
        .where(
            or_(
                InboxItem.client_id == client_id,
                InboxItem.appointment_id.in_(appointments),
                InboxItem.session_id.in_(sessions),
            )
        )
        .values(client_id=None, session_id=None, summary=ERASED_SUMMARY)
    )


async def delete_checkpoints(conn: AsyncConnection, thread_ids: list[str]) -> None:
    """LangGraph checkpoints of these session threads (schema `langgraph`)."""
    if not thread_ids:
        return
    for table in CHECKPOINT_TABLES:
        statement = f"DELETE FROM langgraph.{table} WHERE thread_id = ANY(:threads)"  # noqa: S608  # nosec B608 - fixed names
        await conn.execute(text(statement), {"threads": thread_ids})


async def _delete_sessions(conn: AsyncConnection, sessions: list[uuid.UUID]) -> int:
    threads = await conn.scalars(select(Session.graph_thread_id).where(Session.id.in_(sessions)))
    await delete_checkpoints(conn, list(threads.all()))
    await conn.execute(
        update(Appointment).where(Appointment.session_id.in_(sessions)).values(session_id=None)
    )
    return await _affected(conn, delete(Session).where(Session.id.in_(sessions)))


async def _forget_responses(conn: AsyncConnection, client_id: uuid.UUID) -> None:
    """Stored idempotent responses and delivered (or dead) webhook payloads naming the
    client; pending deliveries still go out (they carry ids only)."""
    named = str(client_id)
    await conn.execute(
        delete(IdempotencyKey).where(
            func.strpos(cast(IdempotencyKey.response_body, Text), named) > 0
        )
    )
    await conn.execute(
        delete(WebhookDelivery).where(
            WebhookDelivery.status.in_(("delivered", "dead")),
            func.strpos(cast(WebhookDelivery.payload, Text), named) > 0,
        )
    )


async def _affected(conn: AsyncConnection, statement: Any) -> int:
    """Rows a DELETE or UPDATE touched."""
    result = await conn.execute(statement)
    return int(result.rowcount)
