"""Staff inbox items (SPEC 9 `staff_alert`, 11.2 `inbox_items`). Every new item is
announced to staff: an email to the company's `inbox_email`, a WhatsApp to
`staff_whatsapp_e164` (SMS as its fallback), and the `inbox_item.created` webhook. Staff
alerts need no client consent (BR-12 covers clients)."""

import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Client, InboxItem
from appointments.db.tenancy import Actor
from appointments.domain.notifications import Route
from appointments.domain.templates import local_time
from appointments.errors import AppError, not_found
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
    session_id: uuid.UUID | None = None,
) -> uuid.UUID:
    result = await conn.execute(
        insert(InboxItem)
        .values(
            company_id=company_id,
            kind=kind,
            client_id=client_id,
            appointment_id=appointment_id,
            session_id=session_id,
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


# --- Staff inbox (SPEC 10.2 Staff) -----------------------------------------------------------


async def list_items(
    conn: AsyncConnection,
    *,
    status: str | None,
    kind: str | None,
    limit: int,
    after: tuple[Any, ...] | None,
) -> list[dict[str, Any]]:
    """Newest first."""
    item = InboxItem
    query = select(item).order_by(item.created_at.desc(), item.id.desc()).limit(limit)
    if status is not None:
        query = query.where(item.status == status)
    if kind is not None:
        query = query.where(item.kind == kind)
    if after is not None:
        query = query.where(tuple_(item.created_at, item.id) < tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


async def close_item(
    conn: AsyncConnection, item_id: uuid.UUID, note: str | None, actor: Actor, now: datetime
) -> dict[str, Any]:
    """`open` → `closed` once; closing again → 409 `invalid_transition`."""
    found = await conn.execute(select(InboxItem).where(InboxItem.id == item_id).with_for_update())
    row = found.mappings().one_or_none()
    if row is None:
        raise not_found()
    if row["status"] != "open":
        raise AppError(409, "invalid_transition", "the inbox item is already closed")
    result = await conn.execute(
        update(InboxItem)
        .where(InboxItem.id == item_id)
        .values(
            status="closed",
            closed_at=now,
            closed_by_type=actor.type,
            closed_by_id=actor.id,
            close_note=note,
        )
        .returning(InboxItem)
    )
    return dict(result.mappings().one())
