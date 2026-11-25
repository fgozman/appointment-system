"""Production `Database`: connects as `app_api` and sets tenant context per transaction."""

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from appointments.db.database import EngineDatabase
from appointments.db.tenancy import Actor

APP_API_PASSWORD = "app-api-test-only"  # throwaway test container


@pytest.fixture(scope="session")
async def app_api_engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    """Provisioning as DEPLOYMENT.md 7.2 describes it: the API role gets LOGIN."""
    admin = create_async_engine(database_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    async with admin.connect() as conn:
        await conn.execute(text(f"ALTER ROLE app_api LOGIN PASSWORD '{APP_API_PASSWORD}'"))
    await admin.dispose()
    url = make_url(database_url).set(username="app_api", password=APP_API_PASSWORD)
    engine = create_async_engine(url, poolclass=NullPool)
    yield engine
    await engine.dispose()


async def test_T_P2_03_tenant_transaction_runs_as_app_api_with_company_and_actor(
    app_api_engine: AsyncEngine,
) -> None:
    database = EngineDatabase(app_api_engine)
    company = uuid.uuid4()
    async with database.tenant(company, Actor("api_key", "key-1", "api")) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT current_user AS role, current_setting('app.company_id') AS company, "
                    "current_setting('app.actor_type') AS actor_type, "
                    "current_setting('app.actor_id') AS actor_id"
                )
            )
        ).one()
    assert (row.role, row.company, row.actor_type, row.actor_id) == (
        "app_api",
        str(company),
        "api_key",
        "key-1",
    )


async def test_T_P2_03_auth_transaction_has_no_tenant_context(
    app_api_engine: AsyncEngine,
) -> None:
    async with EngineDatabase(app_api_engine).auth() as conn:
        company = await conn.scalar(text("SELECT current_setting('app.company_id', true)"))
        visible = await conn.scalar(text("SELECT count(*) FROM companies"))
    assert company in (None, "")
    assert visible == 0
