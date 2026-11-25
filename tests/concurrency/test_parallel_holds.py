"""T-P4-09: concurrent holds on one capacity-1 slot, through the booking service, over real
parallel connections as `app_api`: exactly one hold, every other attempt `slot_taken`."""

import asyncio
import uuid
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from appointments.db.tenancy import Actor, apply_tenant_context
from appointments.domain.clients import ClientContact
from appointments.errors import AppError
from appointments.services import booking, clients
from tests.fakes.random import FakeRandomSource
from tests.integration import factories

PARALLEL = 10
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
START = datetime(2026, 3, 3, 9, 30, tzinfo=ZoneInfo("Europe/Bucharest"))


async def _seed(engine: AsyncEngine, capacity: int) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    async with engine.begin() as conn:
        company = await factories.create_company(conn)
        service = await factories.create_service(conn, company)
        resource = await factories.create_resource(conn, company, capacity=capacity)
        await factories.link_service_resource(conn, company, service, resource)
        await factories.create_schedule_block(
            conn, company, resource, 2, 9 * 60, 12 * 60, date(2026, 1, 1)
        )
        return company, service, resource


async def _race(
    engine: AsyncEngine, company: uuid.UUID, service: uuid.UUID, resource: uuid.UUID
) -> list[str]:
    connections = [await engine.connect() for _ in range(PARALLEL)]
    start = asyncio.Event()

    async def attempt(i: int) -> str:
        conn = connections[i]
        await conn.begin()
        await conn.execute(text("SET LOCAL ROLE app_api"))
        await apply_tenant_context(conn, company, Actor("api_key", None, "api"))
        request = booking.HoldRequest(
            service_id=service,
            resource_id=resource,
            start=START,
            party_size=None,
            contact=ClientContact(f"+4072100{i:04d}", None),  # a different client each
            client_name=None,
        )
        await start.wait()
        try:
            await booking.create_hold(conn, company, request, NOW, FakeRandomSource(seed=i))
            await conn.commit()
            return "held"
        except AppError as error:
            await conn.rollback()
            return error.code

    try:
        tasks = [asyncio.create_task(attempt(i)) for i in range(PARALLEL)]
        await asyncio.sleep(0.2)  # every transaction is open and waiting
        start.set()
        return await asyncio.gather(*tasks)
    finally:
        for conn in connections:
            await conn.close()


@pytest.mark.parametrize("capacity", [1, 2])
async def test_T_P4_09_concurrent_holds_on_one_slot_exactly_capacity_succeed(
    committed_engine: AsyncEngine, capacity: int
) -> None:
    company, service, resource = await _seed(committed_engine, capacity)

    outcomes = await _race(committed_engine, company, service, resource)

    assert outcomes.count("held") == capacity
    assert outcomes.count("slot_taken") == PARALLEL - capacity
    async with committed_engine.connect() as conn:
        held = await conn.scalar(
            text("SELECT count(*) FROM appointments WHERE resource_id = :r AND status = 'held'"),
            {"r": resource},
        )
    assert held == capacity


async def test_T_P4_09_concurrent_first_holds_of_one_new_client_create_it_once(
    committed_engine: AsyncEngine,
) -> None:
    """Flow A step 1 under concurrency: the unique-phone loser finds the winner's client."""
    async with committed_engine.begin() as conn:
        company = await factories.create_company(conn)
    connections = [await committed_engine.connect() for _ in range(PARALLEL)]
    start = asyncio.Event()

    async def attempt(conn: AsyncConnection) -> uuid.UUID:
        await conn.begin()
        await conn.execute(text("SET LOCAL ROLE app_api"))
        await apply_tenant_context(conn, company)
        await start.wait()
        client = await clients.find_or_create(
            conn, company, ClientContact("+40721000999", None), None
        )
        await conn.commit()
        return uuid.UUID(str(client["id"]))

    try:
        tasks = [asyncio.create_task(attempt(c)) for c in connections]
        await asyncio.sleep(0.2)
        start.set()
        ids = await asyncio.gather(*tasks)
    finally:
        for conn in connections:
            await conn.close()
    assert len(set(ids)) == 1
