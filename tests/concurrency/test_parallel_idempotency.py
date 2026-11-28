"""T-P2-05: two concurrent first uses of one `Idempotency-Key`, over real parallel
connections as `app_api`: both get the stored response of the one that committed first,
and only its work remains (the other request's transaction is rolled back)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from fastapi import Request
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from appointments.api.idempotency import create_once
from appointments.db.tenancy import apply_tenant_context
from tests.fakes.clock import FakeClock
from tests.integration import factories

PATH = "/v1/service-categories"


class Body(BaseModel):
    name: str


@dataclass
class Context:
    """The parts of `TenantContext` that `create_once` uses."""

    engine: AsyncEngine
    company_id: uuid.UUID
    clock: FakeClock

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        async with self.engine.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE app_api"))
            await apply_tenant_context(conn, self.company_id)
            yield conn


def _request() -> Request:
    return Request({"type": "http", "method": "POST", "path": PATH, "headers": []})


async def test_T_P2_05_concurrent_first_uses_of_a_key_replay_one_response(
    committed_engine: AsyncEngine,
) -> None:
    async with committed_engine.begin() as conn:
        company = await factories.create_company(conn)
    ctx: Any = Context(committed_engine, company, FakeClock(datetime(2026, 3, 2, tzinfo=UTC)))
    key = uuid.uuid4()
    both_created = asyncio.Barrier(2)  # both checked the key and did the work: a race

    async def create(conn: AsyncConnection) -> dict[str, Any]:
        category = await conn.scalar(
            text(
                "INSERT INTO service_categories (company_id, name) VALUES (:c, 'Consultations') "
                "RETURNING id"
            ),
            {"c": company},
        )
        await both_created.wait()
        return {"id": str(category)}

    responses = await asyncio.wait_for(
        asyncio.gather(
            *(create_once(ctx, _request(), key, Body(name="Consultations"), create) for _ in "ab")
        ),
        timeout=30,
    )

    assert [r.status_code for r in responses] == [201, 201]
    assert responses[0].body == responses[1].body
    async with committed_engine.connect() as conn:
        stored = list(
            await conn.scalars(
                text("SELECT id FROM service_categories WHERE company_id = :c"), {"c": company}
            )
        )
    assert [f'{{"id":"{stored[0]}"}}'.encode()] == [responses[0].body]
