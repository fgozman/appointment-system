"""`Database` for API tests: every transaction is a savepoint on the test's connection.

The connection's outer transaction is rolled back after the test, so API calls and test
setup share one snapshot. Each savepoint switches to the role production would use
(`app_api`, `app_platform`, or the worker's `app_jobs`) so row-level security applies
exactly as in production.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.tenancy import SYSTEM, Actor, apply_tenant_context

_CLEAR = text(
    "SELECT set_config('app.company_id', '', true), set_config('app.actor_type', '', true), "
    "set_config('app.actor_id', '', true), set_config('app.channel', '', true)"
)


class SharedConnectionDatabase:
    def __init__(self, conn: AsyncConnection) -> None:
        self._conn = conn
        self.transactions = 0

    @asynccontextmanager
    async def _savepoint(self, role: str = "app_api") -> AsyncIterator[AsyncConnection]:
        self.transactions += 1
        savepoint = await self._conn.begin_nested()
        try:
            await self._conn.execute(text(f"SET LOCAL ROLE {role}"))
            yield self._conn
        except BaseException:
            await savepoint.rollback()  # also undoes SET LOCAL
            raise
        else:
            await self._conn.execute(_CLEAR)
            await self._conn.execute(text("RESET ROLE"))
            await savepoint.commit()

    def auth(self) -> AbstractAsyncContextManager[AsyncConnection]:
        return self._savepoint()

    def platform(self) -> AbstractAsyncContextManager[AsyncConnection]:
        return self._savepoint("app_platform")

    def jobs(self) -> AbstractAsyncContextManager[AsyncConnection]:
        """The worker's role (BYPASSRLS); jobs set the tenant context per row."""
        return self._savepoint("app_jobs")

    @asynccontextmanager
    async def tenant(
        self, company_id: uuid.UUID, actor: Actor = SYSTEM
    ) -> AsyncIterator[AsyncConnection]:
        async with self._savepoint() as conn:
            await apply_tenant_context(conn, company_id, actor)
            yield conn
