"""Worker jobs. Each call claims one due row (`FOR UPDATE SKIP LOCKED`) inside the caller's
transaction, passing over the rows in `attempt.skip` (they failed recently), reports it
with `attempt.claimed`, sets the row's company as tenant context and processes it; it
returns False when nothing is due. Several workers can run at once: a row is handled
exactly once."""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.crypto import SecretBox
from appointments.db.tenancy import apply_tenant_context
from appointments.ports.clock import Clock
from appointments.ports.email import EmailPort
from appointments.ports.messaging import MessagingPort
from appointments.ports.waitlist import CapacityFreedHook
from appointments.ports.webhooks import WebhookSender
from appointments.services import (
    booking,
    daily_agenda,
    deadlines,
    notifications,
    reminders,
    retention,
    sessions,
    waitlist,
    webhooks,
)
from appointments.services.notices import Notices


@dataclass(frozen=True)
class WorkerDeps:
    clock: Clock
    messaging: MessagingPort
    email: EmailPort
    notices: Notices
    waitlist: CapacityFreedHook
    webhooks: WebhookSender | None = None
    secret_box: SecretBox | None = None  # None: webhook deliveries wait


@dataclass
class Attempt:
    """One job call: the rows to pass over, and the row it claimed (named on failure)."""

    skip: frozenset[uuid.UUID] = frozenset()
    row_id: uuid.UUID | None = field(default=None, init=False)

    def claimed(self, row_id: uuid.UUID) -> None:
        self.row_id = row_id


Job = Callable[[AsyncConnection, WorkerDeps, Attempt], Awaitable[bool]]


async def send_reminder(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    now = deps.clock.now()
    row = await reminders.claim_due(conn, now, attempt.skip)
    if row is None:
        return False
    attempt.claimed(row["id"])
    await apply_tenant_context(conn, row["company_id"])
    await reminders.send(conn, row, now, deps.notices)
    return True


async def send_notification(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    now = deps.clock.now()
    row = await notifications.claim_due(conn, now, attempt.skip)
    if row is None:
        return False
    attempt.claimed(row["id"])
    await apply_tenant_context(conn, row["company_id"])
    await notifications.send(conn, row, now, deps.messaging, deps.email)
    return True


async def expire_hold(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    now = deps.clock.now()
    hold = await booking.claim_expired_hold(conn, now, attempt.skip)
    if hold is None:
        return False
    attempt.claimed(hold["id"])
    await apply_tenant_context(conn, hold["company_id"])
    await booking.expire_hold(conn, hold, now, deps.waitlist)
    return True


async def apply_deadline(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    now = deps.clock.now()
    due = await deadlines.claim_due(conn, now, attempt.skip)
    if due is None:
        return False
    attempt.claimed(due["id"])
    await apply_tenant_context(conn, due["company_id"])
    await deadlines.apply(conn, due, now, deps.waitlist, deps.notices)
    return True


async def time_out_offer(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    now = deps.clock.now()
    offer = await waitlist.claim_timed_out(conn, now, attempt.skip)
    if offer is None:
        return False
    attempt.claimed(offer["id"])
    await apply_tenant_context(conn, offer["company_id"])
    await waitlist.time_out(conn, offer["id"], now, deps.notices)
    return True


async def expire_waitlist_entry(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    now = deps.clock.now()
    entry = await waitlist.claim_expired_entry(conn, now, attempt.skip)
    if entry is None:
        return False
    attempt.claimed(entry["id"])
    await apply_tenant_context(conn, entry["company_id"])
    await waitlist.expire_entry(conn, entry, now, deps.notices)
    return True


async def deliver_webhook(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    if deps.webhooks is None or deps.secret_box is None:
        return False
    now = deps.clock.now()
    row = await webhooks.claim_due(conn, now, attempt.skip)
    if row is None:
        return False
    attempt.claimed(row["id"])
    await apply_tenant_context(conn, row["company_id"])
    await webhooks.deliver(conn, row, now, deps.webhooks, deps.secret_box)
    return True


async def queue_daily_agenda(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    now = deps.clock.now()
    company_id = await daily_agenda.claim_due(conn, now, attempt.skip)
    if company_id is None:
        return False
    attempt.claimed(company_id)
    await apply_tenant_context(conn, company_id)
    await daily_agenda.send(conn, company_id, now)
    return True


async def expire_idle_session(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    """Flow A6: an idle session expires and releases its holds."""
    now = deps.clock.now()
    session = await sessions.claim_idle(conn, now, attempt.skip)
    if session is None:
        return False
    attempt.claimed(session["id"])
    await apply_tenant_context(conn, session["company_id"])
    await sessions.close_session(conn, session, "expired", now, deps.waitlist)
    return True


async def apply_retention(conn: AsyncConnection, deps: WorkerDeps, attempt: Attempt) -> bool:
    """SPEC 14: one company's nightly retention run."""
    now = deps.clock.now()
    company = await retention.claim_due(conn, now, attempt.skip)
    if company is None:
        return False
    attempt.claimed(company["id"])
    await apply_tenant_context(conn, company["id"])
    await retention.apply(conn, company, now, deps.waitlist, deps.notices)
    return True


# Jobs that queue notifications run before the notification job: one pass sends them.
# Offer timeouts run before hold expiry: they extend a waitlist hold for the next round.
JOBS: tuple[tuple[str, Job], ...] = (
    ("waitlist_offers", time_out_offer),
    ("sessions", expire_idle_session),
    ("holds", expire_hold),
    ("deadlines", apply_deadline),
    ("reminders", send_reminder),
    ("daily_agenda", queue_daily_agenda),
    ("waitlist_entries", expire_waitlist_entry),
    ("notifications", send_notification),
    ("webhooks", deliver_webhook),
    ("retention", apply_retention),
)
