"""Daily agenda (SPEC 9 `daily_agenda`): from 18:00 company time, once per local day, the
next day's `booked` and `confirmed` appointments are emailed to the company's
`inbox_email`, one line each: `HH:MM resource, service, reference: status`."""

import uuid
from collections.abc import Collection
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Resource, Service
from appointments.domain.notifications import Route
from appointments.services import notifications
from appointments.services.notifications import Message

AGENDA_TIME = time(18, 0)
STATUS_LABELS = {"booked": "not confirmed", "confirmed": "confirmed"}

# Active companies with an inbox past today's agenda time whose agenda was not yet queued.
_DUE = text(
    """
    SELECT c.id FROM companies c
     WHERE c.status = 'active' AND c.inbox_email IS NOT NULL
       AND (CAST(:now AS timestamptz) AT TIME ZONE c.time_zone)::time >= CAST(:at AS time)
       AND NOT EXISTS (
         SELECT 1 FROM notifications n
          WHERE n.company_id = c.id AND n.template_key = 'daily_agenda'
            AND n.created_at >= (
              (CAST(CAST(:now AS timestamptz) AT TIME ZONE c.time_zone AS date)
                 + CAST(:at AS time)) AT TIME ZONE c.time_zone))
       AND c.id <> ALL(CAST(:skip AS uuid[]))
     ORDER BY c.id
     LIMIT 1
     FOR UPDATE OF c SKIP LOCKED
    """
)


async def claim_due(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> uuid.UUID | None:
    params = {"now": now, "at": AGENDA_TIME, "skip": list(skip)}
    company_id: uuid.UUID | None = await conn.scalar(_DUE, params)
    return company_id


async def send(conn: AsyncConnection, company_id: uuid.UUID, now: datetime) -> None:
    company = await notifications.company_row(conn, company_id)
    tz = ZoneInfo(company["time_zone"])
    tomorrow = now.astimezone(tz).date() + timedelta(days=1)
    day_start = datetime.combine(tomorrow, time(0), tzinfo=tz)
    day_end = datetime.combine(tomorrow + timedelta(days=1), time(0), tzinfo=tz)
    start = func.lower(Appointment.period)
    query = (
        select(
            start.label("start"),
            Appointment.reference_code,
            Appointment.status,
            Resource.name.label("resource"),
            Service.name.label("service"),
        )
        .join(Resource, Resource.id == Appointment.resource_id)
        .join(Service, Service.id == Appointment.service_id)
        .where(
            Appointment.company_id == company_id,
            Appointment.status.in_(tuple(STATUS_LABELS)),
            start >= day_start,
            start < day_end,
        )
        .order_by(start, Resource.name, Appointment.reference_code)
    )
    lines = [
        f"{r.start.astimezone(tz):%H:%M} {r.resource}, {r.service}, {r.reference_code}: "
        f"{STATUS_LABELS[r.status]}"
        for r in await conn.execute(query)
    ]
    values = {
        "company": company["name"],
        "agenda": "\n".join(lines) or "No appointments.",
        "time_zone": tz.key,
    }
    await notifications.queue(
        conn,
        company_id,
        None,
        [Route("email", company["inbox_email"])],
        Message("daily_agenda", values),
        company["default_language"],
        now,
    )
