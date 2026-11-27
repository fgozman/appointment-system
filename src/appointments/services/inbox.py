"""Staff inbox items (SPEC 9 `staff_alert`, 11.2 `inbox_items`). Every new item is
announced to staff: an email to the company's `inbox_email`, a WhatsApp to
`staff_whatsapp_e164` (SMS as its fallback), and the `inbox_item.created` webhook. Staff
alerts need no client consent (BR-12 covers clients)."""

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Client, InboxItem
from appointments.domain.notifications import Route
from appointments.domain.templates import local_time
from appointments.services import notifications, webhooks
from appointments.services.notifications import Message


async def create_item(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    kind: str,
    summary: str,
    now: datetime,
    client_id: uuid.UUID | None = None,
    appointment_id: uuid.UUID | None = None,
) -> uuid.UUID:
    result = await conn.execute(
        insert(InboxItem)
        .values(
            company_id=company_id,
            kind=kind,
            client_id=client_id,
            appointment_id=appointment_id,
            summary=summary,
            created_at=now,
        )
        .returning(InboxItem.id)
    )
    item_id: uuid.UUID = result.scalar_one()
    await _alert_staff(conn, company_id, kind, summary, client_id, appointment_id, now)
    data = {
        "id": str(item_id),
        "kind": kind,
        "summary": summary,
        "client_id": client_id and str(client_id),
        "appointment_id": appointment_id and str(appointment_id),
    }
    await webhooks.emit(conn, company_id, "inbox_item.created", data, now)
    return item_id


async def _alert_staff(
    conn: AsyncConnection,
    company_id: uuid.UUID,
    kind: str,
    summary: str,
    client_id: uuid.UUID | None,
    appointment_id: uuid.UUID | None,
    now: datetime,
) -> None:
    company = await notifications.company_row(conn, company_id)
    groups = []
    if company["inbox_email"]:
        groups.append([Route("email", company["inbox_email"])])
    if company["staff_whatsapp_e164"]:
        phone = company["staff_whatsapp_e164"]
        groups.append([Route("whatsapp", phone), Route("sms", phone)])
    if not groups:
        return
    values = await _values(conn, company, kind, summary, client_id, appointment_id)
    message = Message("staff_alert", values, appointment_id=appointment_id)
    for routes in groups:
        await notifications.queue(
            conn, company_id, None, routes, message, company["default_language"], now
        )


async def _values(
    conn: AsyncConnection,
    company: dict[str, Any],
    kind: str,
    summary: str,
    client_id: uuid.UUID | None,
    appointment_id: uuid.UUID | None,
) -> dict[str, str]:
    values = {"company": company["name"], "alert_kind": kind, "summary": summary}
    if client_id is not None:
        contact = select(Client.phone_e164, Client.email).where(Client.id == client_id)
        client = (await conn.execute(contact)).one()
        values["client_contact"] = " ".join(c for c in (client.phone_e164, client.email) if c)
    if appointment_id is not None:
        booked = select(Appointment.reference_code, Appointment.period).where(
            Appointment.id == appointment_id
        )
        appointment = (await conn.execute(booked)).one()
        tz = ZoneInfo(company["time_zone"])
        values["reference_code"] = appointment.reference_code
        values["start_local"] = local_time(appointment.period.lower, tz)
        values["time_zone"] = tz.key
    return values
