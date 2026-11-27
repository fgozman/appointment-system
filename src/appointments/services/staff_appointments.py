"""Staff use cases on appointments (SPEC 10.2 Staff; BR-14, BR-15): outcomes, payment,
search and the audit trail."""

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.models import Appointment, AppointmentEvent, Client, Resource, Service
from appointments.db.tenancy import Actor
from appointments.errors import AppError, not_found
from appointments.services import webhooks
from appointments.services.booking import Booked, changed, checked_transition, owned

OUTCOMES = ("completed", "no_show")
UNMARKED = ("booked", "confirmed")


async def mark_outcome(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    outcome: str,
    expected_version: int | None,
    actor: Actor,
    now: datetime,
) -> Booked:
    """BR-15: staff mark `booked`/`confirmed` appointments at or after their start;
    nothing is marked automatically."""
    row = await owned(conn, appointment_id, None, expected_version)
    if row["status"] in OUTCOMES:
        raise AppError(422, "already_marked", f"the appointment is already {row['status']}")
    status = checked_transition(row["status"], outcome)
    if now < row["period"].lower:
        raise AppError(422, "not_yet_started", "the appointment has not started yet")
    changes = {
        "status": status,
        "outcome_marked_at": now,
        "outcome_marked_by_type": actor.type,
        "outcome_marked_by_id": actor.id,
    }
    marked = await changed(conn, row, changes, now)
    await webhooks.emit_appointment(conn, f"appointment.{outcome}", marked.appointment, now)
    return marked


@dataclass(frozen=True)
class Payment:
    status: str
    amount: Decimal | None
    currency: str | None
    reference: str | None


PAID_STATUSES = ("partly_paid", "paid")
PAYABLE = ("booked", "confirmed", "completed", "no_show", "cancelled")


async def set_payment(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    payment: Payment,
    expected_version: int | None,
    now: datetime,
) -> Booked:
    """BR-14: staff record what was paid; no payment is processed. `partly_paid` and `paid`
    need the amount, in the fee's currency when the appointment has a fee."""
    row = await owned(conn, appointment_id, None, expected_version)
    if row["status"] not in PAYABLE:
        raise AppError(409, "invalid_transition", f"a {row['status']} appointment takes no payment")
    if payment.status in PAID_STATUSES and payment.amount is None:
        raise AppError(422, "invalid_request", f"{payment.status} needs the paid amount")
    if payment.status == "unpaid" and payment.amount is not None:
        raise AppError(422, "invalid_request", "unpaid takes no paid amount")
    fee_currency = row["fee_currency"]
    if payment.currency is not None and fee_currency and payment.currency != fee_currency:
        raise AppError(422, "invalid_request", f"paid currency must be the fee's {fee_currency}")
    changes = {
        "payment_status": payment.status,
        "paid_amount": payment.amount,
        "paid_currency": payment.currency,
        "payment_reference": payment.reference,
    }
    return await changed(conn, row, changes, now)


async def events(
    conn: AsyncConnection,
    appointment_id: uuid.UUID,
    limit: int,
    after: tuple[Any, ...] | None,
) -> list[dict[str, Any]]:
    """The audit trail, oldest first; 404 for an appointment the caller cannot see."""
    exists = await conn.scalar(select(func.count()).where(Appointment.id == appointment_id))
    if not exists:
        raise not_found()
    event = AppointmentEvent
    query = (
        select(event)
        .where(event.appointment_id == appointment_id)
        .order_by(event.created_at, event.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(tuple_(event.created_at, event.id) > tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]


# --- Agenda and search ----------------------------------------------------------------------

AGENDA_STATUSES = ("booked", "confirmed", "completed", "no_show")


@dataclass(frozen=True)
class AgendaEntry:
    resource_id: uuid.UUID
    resource_name: str
    appointments: list[dict[str, Any]]


async def agenda(
    conn: AsyncConnection,
    day_start: datetime,
    day_end: datetime,
    resource_id: uuid.UUID | None,
) -> list[AgendaEntry]:
    """Appointments starting in `[day_start, day_end)` that are or were taking place
    (no holds, expired or cancelled rows), grouped by resource name, then start."""
    a, s, c, r = Appointment, Service, Client, Resource
    query = (
        select(
            a,
            r.name.label("resource_name"),
            s.name.label("service_name"),
            c.name.label("client_name"),
        )
        .join(r, r.id == a.resource_id)
        .join(s, s.id == a.service_id)
        .outerjoin(c, c.id == a.client_id)
        .where(
            a.status.in_(AGENDA_STATUSES),
            func.lower(a.period) >= day_start,
            func.lower(a.period) < day_end,
        )
        .order_by(r.name, r.id, func.lower(a.period), a.id)
    )
    if resource_id is not None:
        query = query.where(a.resource_id == resource_id)
    grouped: dict[uuid.UUID, AgendaEntry] = {}
    for row in (await conn.execute(query)).mappings():
        entry = grouped.setdefault(
            row["resource_id"], AgendaEntry(row["resource_id"], row["resource_name"], [])
        )
        entry.appointments.append(dict(row))
    return list(grouped.values())


@dataclass(frozen=True)
class Search:
    start_from: datetime | None = None
    start_to: datetime | None = None
    statuses: tuple[str, ...] = ()
    resource_id: uuid.UUID | None = None
    client_id: uuid.UUID | None = None
    outcome_missing: bool = False


async def search(
    conn: AsyncConnection,
    filters: Search,
    now: datetime,
    limit: int,
    after: tuple[Any, ...] | None,
) -> list[dict[str, Any]]:
    """By start, then id. `outcome_missing`: `booked`/`confirmed` that have started."""
    a = Appointment
    start = func.lower(a.period)
    query = select(a).order_by(start, a.id).limit(limit)
    if filters.start_from is not None:
        query = query.where(start >= filters.start_from)
    if filters.start_to is not None:
        query = query.where(start < filters.start_to)
    if filters.statuses:
        query = query.where(a.status.in_(filters.statuses))
    if filters.resource_id is not None:
        query = query.where(a.resource_id == filters.resource_id)
    if filters.client_id is not None:
        query = query.where(a.client_id == filters.client_id)
    if filters.outcome_missing:
        query = query.where(a.status.in_(UNMARKED), start <= now)
    if after is not None:
        query = query.where(tuple_(start, a.id) > tuple_(*after))
    return [dict(r) for r in (await conn.execute(query)).mappings()]
