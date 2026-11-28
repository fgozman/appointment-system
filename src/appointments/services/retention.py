"""Nightly retention job (SPEC 14): once per company per local day, from 03:00 company time,
for every company (a suspended company's data ages out too). One company per transaction,
claimed with `FOR UPDATE SKIP LOCKED`; every statement names the company (the worker's
`app_jobs` bypasses RLS)."""

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, delete, exists, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import (
    Appointment,
    AppointmentEvent,
    Client,
    Company,
    Message,
    Notification,
    SecurityEvent,
    Session,
    WaitlistEntry,
    WaitlistOffer,
)
from appointments.db.tenancy import SYSTEM
from appointments.domain.retention import RUN_AT, Cutoffs, cutoffs, platform_cutoff
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import gdpr
from appointments.services.notices import Notices

# Companies past today's run time whose retention has not run this local day.
_DUE = text(
    """
    SELECT c.id, c.time_zone, c.retention_policy FROM companies c
     WHERE (CAST(:now AS timestamptz) AT TIME ZONE c.time_zone)::time >= CAST(:at AS time)
       AND c.retention_run_on IS DISTINCT FROM
           CAST(CAST(:now AS timestamptz) AT TIME ZONE c.time_zone AS date)
       AND c.id <> ALL(CAST(:skip AS uuid[]))
     ORDER BY c.id
     LIMIT 1
     FOR UPDATE OF c SKIP LOCKED
    """
)
ACTIVE = ("held", "booked", "confirmed")


async def claim_due(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    params = {"now": now, "at": RUN_AT, "skip": list(skip)}
    row = (await conn.execute(_DUE, params)).mappings().first()
    return None if row is None else dict(row)


async def apply(
    conn: AsyncConnection,
    company: dict[str, Any],
    now: datetime,
    hook: CapacityFreedHook,
    notices: Notices,
) -> None:
    company_id: uuid.UUID = company["id"]
    tz = ZoneInfo(company["time_zone"])
    limits = cutoffs(company["retention_policy"] or {}, now, tz)
    await conn.execute(
        update(Company)
        .where(Company.id == company_id)
        .values(retention_run_on=now.astimezone(tz).date())
    )
    await _transcripts(conn, company_id, limits.transcripts)
    owned = and_(
        Appointment.company_id == company_id, func.upper(Appointment.period) < limits.appointments
    )
    await gdpr.anonymise(conn, owned, now)
    await _waitlist(conn, company_id, limits.waitlist)
    await conn.execute(
        delete(Notification).where(
            Notification.company_id == company_id, Notification.created_at < limits.notifications
        )
    )
    await conn.execute(
        delete(AppointmentEvent).where(
            AppointmentEvent.company_id == company_id, AppointmentEvent.created_at < limits.audit
        )
    )
    await _security_events(conn, company_id, limits, now)
    for client_id in await _inactive_clients(conn, company_id, limits.inactive_clients):
        await gdpr.erase(conn, company_id, client_id, SYSTEM, now, hook, notices)


async def _transcripts(conn: AsyncConnection, company_id: uuid.UUID, cutoff: datetime) -> None:
    ended = select(Session.id).where(Session.company_id == company_id, Session.ended_at < cutoff)
    await conn.execute(delete(Message).where(Message.session_id.in_(ended)))
    threads = await conn.scalars(
        select(Session.graph_thread_id).where(
            Session.company_id == company_id, Session.ended_at < cutoff
        )
    )
    await gdpr.delete_checkpoints(conn, list(threads.all()))


async def _waitlist(conn: AsyncConnection, company_id: uuid.UUID, cutoff: datetime) -> None:
    entries = select(WaitlistEntry.id).where(
        WaitlistEntry.company_id == company_id, WaitlistEntry.expires_at < cutoff
    )
    offers = select(WaitlistOffer.id).where(WaitlistOffer.entry_id.in_(entries))
    await conn.execute(delete(Notification).where(Notification.waitlist_offer_id.in_(offers)))
    await conn.execute(delete(WaitlistOffer).where(WaitlistOffer.entry_id.in_(entries)))
    await conn.execute(delete(WaitlistEntry).where(WaitlistEntry.id.in_(entries)))


async def _security_events(
    conn: AsyncConnection, company_id: uuid.UUID, limits: Cutoffs, now: datetime
) -> None:
    await conn.execute(
        delete(SecurityEvent).where(
            or_(
                and_(
                    SecurityEvent.company_id == company_id,
                    SecurityEvent.created_at < limits.security_events,
                ),
                and_(
                    SecurityEvent.company_id.is_(None),
                    SecurityEvent.created_at < platform_cutoff(now),
                ),
            )
        )
    )


async def _inactive_clients(
    conn: AsyncConnection, company_id: uuid.UUID, cutoff: datetime
) -> list[uuid.UUID]:
    active = exists().where(
        Appointment.company_id == company_id,
        Appointment.client_id == Client.id,
        Appointment.status.in_(ACTIVE),
    )
    found = await conn.scalars(
        select(Client.id).where(
            Client.company_id == company_id,
            func.coalesce(Client.last_activity_at, Client.created_at) < cutoff,
            ~active,
        )
    )
    return list(found.all())
