from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from tests.db import run_alembic, scratch_database


@pytest.fixture(scope="module")
async def committed_engine(postgres_url: str) -> AsyncIterator[AsyncEngine]:
    """A migrated scratch database whose rows really commit (no per-test rollback)."""
    async with scratch_database(postgres_url) as url:
        await run_alembic(url, "upgrade", "head")
        engine = create_async_engine(url, poolclass=NullPool)
        yield engine
        await engine.dispose()
