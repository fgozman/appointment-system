"""T-P5-07: two workers polling one database send each due reminder exactly once
(`FOR UPDATE SKIP LOCKED`), over real parallel connections as `app_jobs`."""

import asyncio
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from appointments.services.notices import Notices
from appointments.worker.jobs import WorkerDeps
from appointments.worker.runner import Worker
from tests.fakes.clock import FakeClock
from tests.fakes.email import FakeEmail
from tests.fakes.messaging import FakeMessaging
from tests.fakes.waitlist import RecordingWaitlist
from tests.integration import factories

APPOINTMENTS = 30
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


class SlowMessaging(FakeMessaging):
    """Yields to the event loop on every send, so the two workers interleave."""

    async def send_whatsapp(self, to: str, template: str, variables: Mapping[str, str]) -> str:
        await asyncio.sleep(0.005)
        return await super().send_whatsapp(to, template, variables)


class AppJobsDatabase:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def jobs(self) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE app_jobs"))
            yield conn


async def _seed(engine: AsyncEngine) -> uuid.UUID:
    async with engine.begin() as conn:
        company = await factories.create_company(conn)
        service = await factories.create_service(conn, company)
        resource = await factories.create_resource(conn, company, capacity=APPOINTMENTS)
        for i in range(APPOINTMENTS):
            client = await factories.create_client(conn, company, phone_e164=f"+407210{i:05d}")
            await conn.execute(
                text(
                    "INSERT INTO client_consents (company_id, client_id, channel, granted, "
                    "source, recorded_at) VALUES (:co, :cl, 'whatsapp', true, 'test', :t)"
                ),
                {"co": company, "cl": client, "t": NOW},
            )
            start = NOW + timedelta(hours=2)
            appointment = await factories.insert_appointment(
                conn, company, service, resource, client, start, start + timedelta(minutes=30)
            )
            await conn.execute(
                text(
                    "INSERT INTO reminders (company_id, appointment_id, offset_minutes, send_at) "
                    "VALUES (:c, :a, 120, :s)"
                ),
                {"c": company, "a": appointment, "s": NOW - timedelta(seconds=i)},
            )
        return company


async def test_T_P5_07_two_workers_send_each_due_reminder_exactly_once(
    committed_engine: AsyncEngine,
) -> None:
    company = await _seed(committed_engine)
    messaging = SlowMessaging()
    clock = FakeClock(NOW)

    def worker() -> Worker:
        deps = WorkerDeps(
            clock, messaging, FakeEmail(), Notices("https://api.example.eu"), RecordingWaitlist()
        )
        return Worker(AppJobsDatabase(committed_engine), deps)

    first, second = await asyncio.gather(worker().run_once(), worker().run_once())

    reminders_sent = [m for m in messaging.sent if m.template == "reminder"]
    assert len(reminders_sent) == APPOINTMENTS
    assert set(Counter(m.to for m in reminders_sent).values()) == {1}
    assert first["reminders"] + second["reminders"] == APPOINTMENTS
    assert first["notifications"] + second["notifications"] == APPOINTMENTS
    assert first["notifications"] > 0
    assert second["notifications"] > 0
    async with committed_engine.connect() as conn:
        statuses = await conn.execute(
            text(
                "SELECT r.status, count(*) FROM reminders r WHERE r.company_id = :c "
                "GROUP BY r.status"
            ),
            {"c": company},
        )
        assert dict(statuses.all()) == {"sent": APPOINTMENTS}
        sent = await conn.scalar(
            text("SELECT count(*) FROM notifications WHERE company_id = :c AND status = 'sent'"),
            {"c": company},
        )
        assert sent == APPOINTMENTS

    # a later pass finds nothing left to do
    again = await worker().run_once()
    assert again == {"reminders": 0, "notifications": 0}
