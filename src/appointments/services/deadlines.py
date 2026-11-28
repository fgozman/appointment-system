"""Confirmation deadline (BR-10): a `booked` appointment not confirmed
`confirmation_deadline_minutes` before its start gets the service's `deadline_policy`:
`auto_cancel` cancels it; `keep_unconfirmed` keeps it and creates one inbox item
`unconfirmed`. Appointments that have started are left alone."""

import uuid
from collections.abc import Collection
from datetime import datetime
from typing import Any

from sqlalchemy import and_, exists, func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, Company, InboxItem, Service
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import booking, inbox
from appointments.services.notices import Notices


async def claim_due(
    conn: AsyncConnection, now: datetime, skip: Collection[uuid.UUID] = ()
) -> dict[str, Any] | None:
    deadline = func.coalesce(
        Service.confirmation_deadline_minutes, Company.confirmation_deadline_minutes
    )
    policy = func.coalesce(Service.deadline_policy, Company.deadline_policy)
    start = func.lower(Appointment.period)
    flagged = exists().where(
        and_(InboxItem.appointment_id == Appointment.id, InboxItem.kind == "unconfirmed")
    )
    query = (
        select(
            Appointment.id,
            Appointment.company_id,
            Appointment.reference_code,
            Appointment.client_id,
            policy.label("policy"),
        )
        .join(
            Service,
            and_(
                Service.company_id == Appointment.company_id, Service.id == Appointment.service_id
            ),
        )
        .join(Company, Company.id == Appointment.company_id)
        .where(
            Appointment.status == "booked",
            start > now,
            start - func.make_interval(0, 0, 0, 0, 0, deadline) <= now,
            ~flagged,
            Appointment.id.not_in(skip),
        )
        .order_by(start, Appointment.id)
        .limit(1)
        .with_for_update(of=Appointment, skip_locked=True)
    )
    row = (await conn.execute(query)).mappings().one_or_none()
    return None if row is None else dict(row)


async def apply(
    conn: AsyncConnection,
    due: dict[str, Any],
    now: datetime,
    waitlist: CapacityFreedHook,
    notices: Notices,
) -> None:
    if due["policy"] == "auto_cancel":
        await booking.auto_cancel(conn, due["id"], now, waitlist, notices)
        return
    await inbox.create_item(
        conn,
        due["company_id"],
        "unconfirmed",
        f"{due['reference_code']} is not confirmed and starts soon",
        now,
        client_id=due["client_id"],
        appointment_id=due["id"],
    )
