from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from tests.db import rolled_back_connection, run_alembic, scratch_database


async def _extensions(url: str) -> set[str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(text("SELECT extname FROM pg_extension"))
            return set(rows.scalars())
    finally:
        await engine.dispose()


async def _version(url: str) -> str | None:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(text("SELECT to_regclass('alembic_version') IS NOT NULL"))
            if not exists:
                return None
            version: str | None = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            return version
    finally:
        await engine.dispose()


async def test_T_P0_03_upgrade_head_then_downgrade_one_on_empty_database(
    postgres_url: str,
) -> None:
    async with scratch_database(postgres_url) as url:
        await run_alembic(url, "upgrade", "head")
        assert {"btree_gist", "citext"} <= await _extensions(url)
        head = await _version(url)
        assert head is not None

        await run_alembic(url, "downgrade", "-1")
        previous = await _version(url)
        assert previous not in (None, head)

        await run_alembic(url, "upgrade", "head")
        assert await _version(url) == head


async def test_T_P0_03_downgrade_to_base_removes_extensions(postgres_url: str) -> None:
    async with scratch_database(postgres_url) as url:
        await run_alembic(url, "upgrade", "head")
        await run_alembic(url, "downgrade", "base")
        assert await _version(url) is None
        assert not {"btree_gist", "citext"} & await _extensions(url)
        await run_alembic(url, "upgrade", "head")


async def test_T_P0_03_upgrade_head_is_idempotent(postgres_url: str) -> None:
    async with scratch_database(postgres_url) as url:
        await run_alembic(url, "upgrade", "head")
        head = await _version(url)
        await run_alembic(url, "upgrade", "head")
        assert await _version(url) == head


async def test_db_connection_fixture_rolls_back(db_connection: AsyncConnection) -> None:
    await db_connection.execute(text("CREATE TABLE rollback_probe (id int)"))
    assert await db_connection.scalar(text("SELECT to_regclass('rollback_probe')")) is not None
    engine = db_connection.engine
    async with rolled_back_connection(engine) as other:
        # Uncommitted DDL from the fixture's transaction is invisible elsewhere.
        assert await other.scalar(text("SELECT to_regclass('rollback_probe')")) is None
