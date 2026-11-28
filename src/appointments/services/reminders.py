"""Reminders (BR-09, Flow B 1): scheduled at booking, sent once by the worker, skipped once
the appointment is confirmed or no longer `booked`."""

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Reminder
from appointments.domain.companies import may_send_messages
from appointments.domain.reminders import QuietHours, reminder_schedule
from appointments.services import notifications
from appointments.services.notices import Notices


async def schedule(
    conn: AsyncConnection, appointment: dict[str, Any], offsets: list[int], now: datetime
) -> None:
    """One `pending` row per offset not already past, shifted out of quiet hours."""
    company = await notifications.company_row(conn, appointment["company_id"])
    quiet = QuietHours(
        company["quiet_hours_start"], company["quiet_hours_end"], ZoneInfo(company["time_zone"])
    )
    for offset, send_at in reminder_schedule(appointment["period"].lower, now, offsets, quiet):
        await conn.execute(
            insert(Reminder).values(
                company_id=appointment["company_id"],
                appointment_id=appointment["id"],
                offset_minutes=offset,
                send_at=send_at,
                created_at=now,
            )
        )


async def skip_pending(conn: AsyncConnection, appointment_id: uuid.UUID) -> None:
    """Flow B 4: a confirmed appointment gets no further reminders."""
    await conn.execute(
        update(Reminder)
        .where(Reminder.appointment_id == appointment_id, Reminder.status == "pending")
        .values(status="skipped")
    )


async def claim_due(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    query = (
        select(Reminder)
        .where(Reminder.status == "pending", Reminder.send_at <= now, Reminder.id.not_in(skip))
        .order_by(Reminder.send_at, Reminder.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def send(
    conn: AsyncConnection, reminder: dict[str, Any], now: datetime, notices: Notices
) -> str:
    """Queue the `reminder` message for a still `booked`, not yet started appointment.
    Returns the reminder's new status: `sent`, `skipped` or `failed` (no channel)."""
    query = select(Appointment).where(Appointment.id == reminder["appointment_id"])
    appointment = dict((await conn.execute(query)).mappings().one())
    company = await notifications.company_row(conn, appointment["company_id"])
    due = appointment["status"] == "booked" and appointment["period"].lower > now
    if not due or not may_send_messages(company["status"]):
        status = "skipped"
    elif await notices.notify(conn, "reminder", appointment, now) is None:
        status = "failed"
    else:
        status = "sent"
    await conn.execute(
        update(Reminder)
        .where(Reminder.id == reminder["id"])
        .values(status=status, sent_at=now if status == "sent" else None)
    )
    return status
