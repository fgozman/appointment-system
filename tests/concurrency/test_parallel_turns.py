"""One turn per session at a time (SPEC 12.1): a message while another request's turn of the
same session is running → 409 `session_busy`, over real parallel connections as `app_api`.
The graph is a stub that holds the first turn open until the second has been refused."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from appointments.conversation.deps import Deps
from appointments.conversation.graph import Graph
from appointments.db.tenancy import SYSTEM, Actor, apply_tenant_context
from appointments.errors import AppError
from appointments.services.sessions import Conversations
from tests.fakes.clock import FakeClock
from tests.integration import factories

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


class AppApiDatabase:
    """`EngineDatabase.tenant` as `app_api` (RLS applies, as in production)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def tenant(
        self, company_id: uuid.UUID, actor: Actor = SYSTEM
    ) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            await conn.execute(text("SET LOCAL ROLE app_api"))
            await apply_tenant_context(conn, company_id, actor)
            yield conn


class HeldGraph:
    """Each run waits for `release`; counts runs."""

    checkpointer = None

    def __init__(self, client_id: uuid.UUID) -> None:
        self.client_id = client_id
        self.running = asyncio.Event()
        self.release = asyncio.Event()
        self.runs = 0

    async def aget_state(self, config: Any) -> Any:
        return SimpleNamespace(values={})

    async def ainvoke(self, values: Any, config: Any, context: Any) -> dict[str, Any]:
        self.runs += 1
        self.running.set()
        await self.release.wait()
        return {"texts": ["ok"], "client_id": str(self.client_id), "status": "open"}


async def _seed(engine: AsyncEngine) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    async with engine.begin() as conn:
        company = await factories.create_company(conn)
        client = await factories.create_client(conn, company)
        session = await conn.scalar(
            text(
                "INSERT INTO sessions (company_id, client_id, channel, graph_thread_id, "
                "started_at, last_activity_at) VALUES (:c, :cl, 'chat', :t, :n, :n) RETURNING id"
            ),
            {"c": company, "cl": client, "t": str(uuid.uuid4()), "n": NOW},
        )
    return company, client, session


async def test_T_P8_05_second_message_during_a_turn_is_session_busy(
    committed_engine: AsyncEngine,
) -> None:
    company, client, session = await _seed(committed_engine)
    graph = HeldGraph(client)
    deps = cast(
        Deps,
        SimpleNamespace(
            database=AppApiDatabase(committed_engine),
            clock=FakeClock(NOW),
            tracer=Deps.__dataclass_fields__["tracer"].default,
            waitlist=None,
        ),
    )
    conversations = Conversations(cast(Graph, graph), deps)

    first = asyncio.create_task(conversations.message(company, session, "hello", None))
    await asyncio.wait_for(graph.running.wait(), 10)
    with pytest.raises(AppError) as refused:
        await conversations.message(company, session, "again", None)
    graph.release.set()
    done = await first

    assert (refused.value.status, refused.value.code) == (409, "session_busy")
    assert done.session["turns"] == 1
    assert done.session["turn_started_at"] is None
    third = await conversations.message(company, session, "later", None)
    assert third.session["turns"] == 2
    assert graph.runs == 2
