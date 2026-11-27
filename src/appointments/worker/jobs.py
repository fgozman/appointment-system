"""Worker jobs. Each call claims one due row (`FOR UPDATE SKIP LOCKED`) inside the caller's
transaction, sets the row's company as tenant context and processes it; it returns False
when nothing is due. Several workers can run at once: a row is handled exactly once."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.tenancy import apply_tenant_context
from appointments.ports.clock import Clock
from appointments.ports.email import EmailPort
from appointments.ports.messaging import MessagingPort
from appointments.ports.waitlist import CapacityFreedHook
from appointments.services import notifications, reminders
from appointments.services.notices import Notices


@dataclass(frozen=True)
class WorkerDeps:
    clock: Clock
    messaging: MessagingPort
    email: EmailPort
    notices: Notices
    waitlist: CapacityFreedHook


Job = Callable[[AsyncConnection, WorkerDeps], Awaitable[bool]]


async def send_reminder(conn: AsyncConnection, deps: WorkerDeps) -> bool:
    now = deps.clock.now()
    row = await reminders.claim_due(conn, now)
    if row is None:
        return False
    await apply_tenant_context(conn, row["company_id"])
    await reminders.send(conn, row, now, deps.notices)
    return True


async def send_notification(conn: AsyncConnection, deps: WorkerDeps) -> bool:
    now = deps.clock.now()
    row = await notifications.claim_due(conn, now)
    if row is None:
        return False
    await apply_tenant_context(conn, row["company_id"])
    await notifications.send(conn, row, now, deps.messaging, deps.email)
    return True


# Reminders queue notifications, so they run first: one pass sends both.
JOBS: tuple[tuple[str, Job], ...] = (
    ("reminders", send_reminder),
    ("notifications", send_notification),
)
