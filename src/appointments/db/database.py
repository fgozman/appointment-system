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

    def platform(self) -> AbstractAsyncContextManager[AsyncConnection]:
        """A transaction as `app_platform`: companies, company users, security events only."""
        ...


class EngineDatabase:
    """Production `Database` over the `app_api` and `app_platform` engines."""

    def __init__(self, engine: AsyncEngine, platform_engine: AsyncEngine | None = None) -> None:
        self._engine = engine
        self._platform_engine = platform_engine or engine

    @asynccontextmanager
    async def platform(self) -> AsyncIterator[AsyncConnection]:
        async with self._platform_engine.begin() as conn:
            yield conn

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
