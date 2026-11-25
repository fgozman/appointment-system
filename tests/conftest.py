from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.community.postgres import PostgresContainer

from tests.db import POSTGRES_IMAGE, rolled_back_connection, run_alembic


@pytest.fixture(scope="session")
def postgres_url() -> Iterator[str]:
    """Admin URL of a session-wide PostgreSQL 16 container (empty `appointments` database)."""
    with PostgresContainer(POSTGRES_IMAGE, dbname="appointments", driver="asyncpg") as container:
        yield container.get_connection_url()


@pytest.fixture(scope="session")
async def database_url(postgres_url: str) -> str:
    """The container database, migrated to head once per session."""
    await run_alembic(postgres_url, "upgrade", "head")
    return postgres_url


@pytest.fixture(scope="session")
async def db_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(database_url, poolclass=NullPool)
    yield engine
    await engine.dispose()


@pytest.fixture
async def db_connection(db_engine: AsyncEngine) -> AsyncIterator[AsyncConnection]:
    """Per-test connection; everything it does is rolled back."""
    async with rolled_back_connection(db_engine) as conn:
        yield conn
