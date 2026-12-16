from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool
from testcontainers.community.postgres import PostgresContainer

from tests.db import POSTGRES_IMAGE, rolled_back_connection, run_alembic

# Model provider credentials LangChain and `Settings` read from the environment. A developer's
# shell often has them; tests that need one set it themselves (T-D-19).
MODEL_CREDENTIALS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_PROFILE",
    "AWS_REGION",
    "AWS_DEFAULT_REGION",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "GOOGLE_CLOUD_PROJECT",
    "GOOGLE_CLOUD_LOCATION",
)


@pytest.fixture(autouse=True)
def _no_ambient_model_credentials(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Results never depend on the shell's provider keys; `-m eval` keeps them (real models)."""
    if request.node.get_closest_marker("eval") is not None:
        return
    for name in MODEL_CREDENTIALS:
        monkeypatch.delenv(name, raising=False)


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
