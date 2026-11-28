"""T-D-04: database roles are created by migrations (DEPLOYMENT.md 7.2, 11)."""

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

from tests.db import run_alembic, scratch_database

APP_ROLES = ("app_api", "app_jobs", "app_platform")


async def _alembic_version_and_tables(url: str) -> tuple[str | None, int]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            version = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            tables = await conn.scalar(
                text("SELECT count(*) FROM pg_tables WHERE schemaname = 'public'")
            )
            return version, int(tables or 0)
    finally:
        await engine.dispose()


async def test_T_D_04_migrate_is_idempotent(postgres_url: str) -> None:
    async with scratch_database(postgres_url) as url:
        await run_alembic(url, "upgrade", "head")
        first = await _alembic_version_and_tables(url)
        await run_alembic(url, "upgrade", "head")
        assert await _alembic_version_and_tables(url) == first


async def test_T_D_04_roles_exist_with_expected_attributes(
    db_connection: AsyncConnection,
) -> None:
    rows = await db_connection.execute(
        text(
            "SELECT rolname, rolbypassrls, rolsuper, rolcreaterole, rolcreatedb "
            "FROM pg_roles WHERE rolname LIKE 'app\\_%'"
        )
    )
    roles = {r.rolname: r for r in rows}
    assert {"app_api", "app_jobs", "app_platform", "app_readonly"} <= roles.keys()
    assert roles["app_jobs"].rolbypassrls
    for name in ("app_api", "app_platform", "app_readonly"):
        assert not roles[name].rolbypassrls, name
    for role in roles.values():
        assert not role.rolsuper, role.rolname
        assert not role.rolcreaterole, role.rolname
        assert not role.rolcreatedb, role.rolname


@pytest.mark.parametrize("role", APP_ROLES)
@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE ddl_probe (id int)",
        "ALTER TABLE appointments ADD COLUMN ddl_probe int",
        "DROP TABLE appointments",
        "TRUNCATE appointments",
        "CREATE SCHEMA ddl_probe",
    ],
)
async def test_T_D_04_app_roles_cannot_run_ddl(
    db_connection: AsyncConnection, role: str, ddl: str
) -> None:
    await db_connection.execute(text(f"SET LOCAL ROLE {role}"))
    with pytest.raises(DBAPIError, match=r"permission denied|must be owner"):
        async with db_connection.begin_nested():
            await db_connection.execute(text(ddl))


TENANT_TABLES = (
    "appointments",
    "clients",
    "services",
    "resources",
    "sessions",
    "messages",
    "api_keys",
    "model_registry",
)


@pytest.mark.parametrize("table", TENANT_TABLES)
async def test_T_D_04_app_platform_cannot_read_tenant_tables(
    db_connection: AsyncConnection, table: str
) -> None:
    await db_connection.execute(text("SET LOCAL ROLE app_platform"))
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db_connection.begin_nested():
            await db_connection.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))


async def test_T_D_04_app_platform_can_use_its_three_tables(
    db_connection: AsyncConnection,
) -> None:
    await db_connection.execute(text("SET LOCAL ROLE app_platform"))
    for table in ("companies", "company_users", "security_events"):
        await db_connection.execute(text(f"SELECT 1 FROM {table} LIMIT 1"))


async def test_T_D_05_readiness_reads_the_migration_version_as_app_api(
    db_connection: AsyncConnection,
) -> None:
    """/ready runs as app_api in deployed environments (found by T-P10-04)."""
    from appointments.db.migrations import applied_revisions, expected_heads

    await db_connection.execute(text("SET LOCAL ROLE app_api"))
    assert await applied_revisions(db_connection) == expected_heads()


@pytest.mark.parametrize("role", ["app_api", "app_jobs", "app_platform"])
async def test_T_D_04_no_role_can_change_the_migration_version(
    db_connection: AsyncConnection, role: str
) -> None:
    await db_connection.execute(text(f"SET LOCAL ROLE {role}"))
    with pytest.raises(DBAPIError, match="permission denied"):
        async with db_connection.begin_nested():
            await db_connection.execute(text("UPDATE alembic_version SET version_num = 'x'"))
