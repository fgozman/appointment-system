"""Transactions for request handling, with tenant context set from the principal."""

import uuid
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from appointments.db.tenancy import SYSTEM, Actor, apply_tenant_context


class Database(Protocol):
    def auth(self) -> AbstractAsyncContextManager[AsyncConnection]:
        """A transaction without tenant context, for the auth lookup functions only."""
        ...

    def tenant(
        self, company_id: uuid.UUID, actor: Actor = SYSTEM
    ) -> AbstractAsyncContextManager[AsyncConnection]:
        """A transaction with `app.company_id` (and the actor) set; commits on success."""
        ...


class EngineDatabase:
    """Production `Database` over the `app_api` engine."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    @asynccontextmanager
    async def auth(self) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            yield conn

    @asynccontextmanager
    async def tenant(
        self, company_id: uuid.UUID, actor: Actor = SYSTEM
    ) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            await apply_tenant_context(conn, company_id, actor)
            yield conn
