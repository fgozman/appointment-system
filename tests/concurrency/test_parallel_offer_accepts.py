"""T-P7-06: concurrent accepts of one slot's offers, through the waitlist service, over real
parallel connections as `app_api`: exactly one booking, every other accept `offer_taken`."""

import asyncio
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from appointments.db.tenancy import Actor, apply_tenant_context
from appointments.domain.clients import ClientContact
from appointments.errors import AppError
from appointments.services import booking, waitlist
from appointments.services.notices import Notices
from tests.fakes.clock import FakeClock
from tests.fakes.random import FakeRandomSource
from tests.integration import factories

PARALLEL = 8
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
TZ = ZoneInfo("Europe/Bucharest")
START = datetime(2026, 3, 3, 9, 30, tzinfo=TZ)
NOTICES = Notices("https://api.example.eu")


async def _seed(engine: AsyncEngine, waitlist_first: bool) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A company whose broadcast policy offers one freed slot to PARALLEL entries."""
    async with engine.begin() as conn:
        company = await factories.create_company(conn)
        policy = {"offer_mode": "broadcast", "waitlist_first": waitlist_first}
        await conn.execute(
            text(
                "UPDATE companies SET waitlist_policy = waitlist_policy || CAST(:p AS jsonb) "
                "WHERE id = :c"
            ),
            {"p": json.dumps(policy), "c": company},
        )
        service = await factories.create_service(conn, company)
        resource = await factories.create_resource(conn, company)
        await factories.link_service_resource(conn, company, service, resource)
        await factories.create_schedule_block(
            conn, company, resource, 2, 9 * 60, 12 * 60, date(2026, 1, 1)
        )
        client = await factories.create_client(conn, company)
        await conn.execute(text("SET LOCAL ROLE app_api"))  # RLS, as in production
        await apply_tenant_context(conn, company)
        for i in range(PARALLEL):
            request = waitlist.JoinRequest(
                service_id=service,
                resource_id=None,
                wanted_from=START - timedelta(hours=1),
                wanted_to=START + timedelta(hours=2),
                contact=ClientContact(f"+4072100{i:04d}", None),
                client_name=None,
                consents=("sms",),
            )
            await waitlist.join(conn, company, request, NOW, NOTICES)
        end = START + timedelta(minutes=30)
        booked = await factories.insert_appointment(
            conn, company, service, resource, client, START, end
        )
        hook = waitlist.Waitlist(FakeClock(NOW), FakeRandomSource(seed=1), NOTICES)
        await booking.cancel(conn, booked, None, None, NOW, hook, NOTICES)
        offers = list(await conn.scalars(text("SELECT id FROM waitlist_offers")))
    return company, offers


async def _race(engine: AsyncEngine, company: uuid.UUID, offers: list[uuid.UUID]) -> list[str]:
    connections = [await engine.connect() for _ in offers]
    start = asyncio.Event()

    async def attempt(i: int) -> str:
        conn = connections[i]
        await conn.begin()
        await conn.execute(text("SET LOCAL ROLE app_api"))
        await apply_tenant_context(conn, company, Actor("api_key", None, "api"))
        await start.wait()
        try:
            await waitlist.accept(conn, offers[i], NOW, NOTICES, FakeRandomSource(seed=i))
            await conn.commit()
            return "booked"
        except AppError as error:
            await conn.rollback()
            return error.code

    try:
        tasks = [asyncio.create_task(attempt(i)) for i in range(len(offers))]
        await asyncio.sleep(0.2)  # every transaction is open and waiting
        start.set()
        return await asyncio.gather(*tasks)
    finally:
        for conn in connections:
            await conn.close()


@pytest.mark.parametrize("waitlist_first", [True, False], ids=["held", "no_hold"])
async def test_T_P7_06_concurrent_accepts_make_exactly_one_booking(
    committed_engine: AsyncEngine, waitlist_first: bool
) -> None:
    company, offers = await _seed(committed_engine, waitlist_first)
    assert len(offers) == PARALLEL

    outcomes = await _race(committed_engine, company, offers)

    assert outcomes.count("booked") == 1
    assert outcomes.count("offer_taken") == PARALLEL - 1
    async with committed_engine.connect() as conn:
        booked = await conn.scalar(
            text("SELECT count(*) FROM appointments WHERE company_id = :c AND status = 'booked'"),
            {"c": company},
        )
        statuses = list(
            await conn.scalars(
                text("SELECT status FROM waitlist_offers WHERE company_id = :c ORDER BY status"),
                {"c": company},
            )
        )
    assert booked == 1
    assert statuses == ["accepted"] + ["taken"] * (PARALLEL - 1)
