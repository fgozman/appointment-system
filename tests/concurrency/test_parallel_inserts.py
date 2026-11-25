"""T-P1-05: the database alone prevents over-booking under real concurrency (SPEC 11.3)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from appointments.db.tenancy import Actor, apply_tenant_context
from tests.db import run_alembic, scratch_database
from tests.integration import factories
from tests.integration.conftest import Tenant

PARALLEL = 10
T10 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)


@pytest.fixture(scope="module")
async def committed_engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    """A migrated scratch database whose rows really commit (no per-test rollback)."""
    async with scratch_database(postgres_url) as url:
        await run_alembic(url, "upgrade", "head")
        engine = create_async_engine(url, poolclass=NullPool)
        yield engine
        await engine.dispose()


async def _seed(engine: AsyncEngine, capacity: int) -> Tenant:
    async with engine.begin() as conn:
        company_id = await factories.create_company(conn)
        return Tenant(
            company_id=company_id,
            service_id=await factories.create_service(conn, company_id),
            resource_id=await factories.create_resource(conn, company_id, capacity=capacity),
            client_id=await factories.create_client(conn, company_id),
        )


async def _race(engine: AsyncEngine, t: Tenant) -> list[str]:
    """Open PARALLEL transactions as app_api, then insert the same slot from all at once."""
    connections = [await engine.connect() for _ in range(PARALLEL)]
    start = asyncio.Event()

    async def attempt(i: int) -> str:
        conn = connections[i]
        await conn.begin()
        await conn.execute(text("SET LOCAL ROLE app_api"))
        await apply_tenant_context(conn, t.company_id, Actor(type="client", channel="api"))
        await start.wait()
        try:
            await factories.insert_appointment(
                conn,
                t.company_id,
                t.service_id,
                t.resource_id,
                t.client_id,
                T10 + timedelta(minutes=i % 3),  # different but overlapping periods
                T10 + timedelta(minutes=30),
            )
            await conn.commit()
            return "committed"
        except DBAPIError as error:
            await conn.rollback()
            return factories.sqlstate(error) or "unknown"

    try:
        tasks = [asyncio.create_task(attempt(i)) for i in range(PARALLEL)]
        await asyncio.sleep(0.2)  # every transaction is open and waiting
        start.set()
        return await asyncio.gather(*tasks)
    finally:
        for conn in connections:
            await conn.close()


async def _active_count(engine: AsyncEngine, resource_id: uuid.UUID) -> int:
    async with engine.connect() as conn:
        count = await conn.scalar(
            text(
                "SELECT count(*) FROM appointments WHERE resource_id = :r "
                "AND status IN ('held', 'booked', 'confirmed')"
            ),
            {"r": resource_id},
        )
        return int(count or 0)


@pytest.mark.parametrize("capacity", [1, 2])
async def test_T_P1_05_concurrent_inserts_commit_exactly_capacity(
    committed_engine: AsyncEngine, capacity: int
) -> None:
    tenant = await _seed(committed_engine, capacity)

    outcomes = await _race(committed_engine, tenant)

    assert outcomes.count("committed") == capacity
    assert outcomes.count("23P01") == PARALLEL - capacity
    assert await _active_count(committed_engine, tenant.resource_id) == capacity
