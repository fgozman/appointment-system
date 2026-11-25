"""T-P1-11: row-level security as `app_api` (SPEC 11.4)."""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.tenancy import Actor, apply_tenant_context
from tests.integration import factories
from tests.integration.conftest import Tenant

T10 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
INSUFFICIENT_PRIVILEGE = "42501"


async def _tenant_tables(conn: AsyncConnection) -> list[str]:
    rows = await conn.execute(
        text(
            "SELECT c.table_name FROM information_schema.columns c "
            "JOIN information_schema.tables t USING (table_schema, table_name) "
            "WHERE c.table_schema = 'public' AND c.column_name = 'company_id' "
            "AND t.table_type = 'BASE TABLE' ORDER BY 1"
        )
    )
    return list(rows.scalars())


@pytest.fixture
async def company_a(db_connection: AsyncConnection, tenant: Tenant) -> Tenant:
    """Company A with an appointment, events, a session and a model override."""
    c = tenant.company_id
    await factories.insert_appointment(
        db_connection,
        c,
        tenant.service_id,
        tenant.resource_id,
        tenant.client_id,
        T10,
        T10 + timedelta(minutes=30),
    )
    await db_connection.execute(
        text(
            "INSERT INTO model_registry (company_id, node, provider, model) VALUES "
            "(NULL, 'rls_probe_node', 'anthropic', 'global-model'), "
            "(:c, 'rls_probe_node', 'ollama', 'company-a-model')"
        ),
        {"c": c},
    )
    await db_connection.execute(
        text(
            "INSERT INTO security_events (company_id, actor_type, event_type, outcome) "
            "VALUES (:c, 'system', 'probe', 'success'), (NULL, 'system', 'probe', 'failure')"
        ),
        {"c": c},
    )
    return tenant


async def _as_api(conn: AsyncConnection, company_id: uuid.UUID) -> None:
    await conn.execute(text("SET LOCAL ROLE app_api"))
    await apply_tenant_context(conn, company_id)


async def test_T_P1_11_every_tenant_table_has_rls_and_a_policy(
    db_connection: AsyncConnection,
) -> None:
    tables = await _tenant_tables(db_connection)
    assert len(tables) >= 28
    rows = await db_connection.execute(
        text(
            "SELECT c.relname, c.relrowsecurity, count(p.policyname) "
            "FROM pg_class c LEFT JOIN pg_policies p "
            "ON p.tablename = c.relname AND p.schemaname = 'public' "
            "WHERE c.relname = ANY(:t) AND c.relnamespace = 'public'::regnamespace "
            "GROUP BY 1, 2"
        ),
        {"t": [*tables, "companies"]},
    )
    missing = [(name, rls, n) for name, rls, n in rows if not rls or n == 0]
    assert missing == []


async def test_T_P1_11_other_company_sees_zero_rows(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    tables = await _tenant_tables(db_connection)
    company_b = await factories.create_company(db_connection)
    await _as_api(db_connection, company_b)
    for table in tables:
        visible = await db_connection.scalar(
            text(f"SELECT count(*) FROM {table} WHERE company_id = :a"),
            {"a": company_a.company_id},
        )
        assert visible == 0, table
    companies = await db_connection.scalar(text("SELECT array_agg(id) FROM companies"))
    assert companies == [company_b]


async def test_T_P1_11_own_rows_visible(db_connection: AsyncConnection, company_a: Tenant) -> None:
    await _as_api(db_connection, company_a.company_id)
    for table in ("appointments", "appointment_events", "clients", "security_events"):
        assert await db_connection.scalar(text(f"SELECT count(*) FROM {table}")) == 1, table
    assert await db_connection.scalar(text("SELECT count(*) FROM companies")) == 1


async def test_T_P1_11_no_tenant_context_sees_nothing(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    await db_connection.execute(text("SET LOCAL ROLE app_api"))
    for table in ("appointments", "clients", "companies"):
        assert await db_connection.scalar(text(f"SELECT count(*) FROM {table}")) == 0


async def test_T_P1_11_writing_a_row_for_another_company_is_refused(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    company_b = await factories.create_company(db_connection)
    await _as_api(db_connection, company_b)
    with pytest.raises(DBAPIError) as caught:
        async with db_connection.begin_nested():
            await factories.create_client(db_connection, company_a.company_id)
    assert factories.sqlstate(caught.value) == INSUFFICIENT_PRIVILEGE

    updated = await db_connection.execute(
        text("UPDATE clients SET name = 'x' WHERE company_id = :a"),
        {"a": company_a.company_id},
    )
    assert updated.rowcount == 0
    deleted = await db_connection.execute(
        text("DELETE FROM appointments WHERE company_id = :a"), {"a": company_a.company_id}
    )
    assert deleted.rowcount == 0


async def test_T_P1_11_cannot_move_own_row_to_another_company(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    company_b = await factories.create_company(db_connection)
    await _as_api(db_connection, company_a.company_id)
    with pytest.raises(DBAPIError) as caught:
        async with db_connection.begin_nested():
            await db_connection.execute(
                text("UPDATE clients SET company_id = :b"), {"b": company_b}
            )
    assert factories.sqlstate(caught.value) == INSUFFICIENT_PRIVILEGE


async def test_T_P1_11_global_model_rows_readable_company_overrides_isolated(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    company_b = await factories.create_company(db_connection)
    await _as_api(db_connection, company_b)
    models = await db_connection.execute(
        text("SELECT company_id, model FROM model_registry WHERE node = 'rls_probe_node'")
    )
    assert models.all() == [(None, "global-model")]
    with pytest.raises(DBAPIError) as caught:
        async with db_connection.begin_nested():
            await db_connection.execute(
                text(
                    "INSERT INTO model_registry (company_id, node, provider, model) "
                    "VALUES (NULL, 'other_node', 'anthropic', 'm')"
                )
            )
    assert factories.sqlstate(caught.value) == INSUFFICIENT_PRIVILEGE
    changed = await db_connection.execute(
        text("UPDATE model_registry SET model = 'hijack' WHERE company_id IS NULL")
    )
    assert changed.rowcount == 0


async def test_T_P1_11_api_cannot_write_audit_events_or_create_companies(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    await _as_api(db_connection, company_a.company_id)
    for statement in (
        "INSERT INTO appointment_events (company_id, appointment_id, to_status, actor_type) "
        "SELECT company_id, id, 'booked', 'system' FROM appointments",
        "INSERT INTO companies (name, slug, default_language) VALUES ('x', 'x', 'ro')",
        "DELETE FROM companies",
    ):
        with pytest.raises(DBAPIError) as caught:
            async with db_connection.begin_nested():
                await db_connection.execute(text(statement))
        assert factories.sqlstate(caught.value) == INSUFFICIENT_PRIVILEGE, statement


async def test_T_P1_11_tenant_context_carries_actor_into_audit(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    await db_connection.execute(text("SET LOCAL ROLE app_api"))
    await apply_tenant_context(
        db_connection,
        company_a.company_id,
        Actor(type="api_key", id="key-1", channel="chat"),
    )
    appointment_id = await db_connection.scalar(text("SELECT id FROM appointments"))
    await db_connection.execute(
        text(
            "UPDATE appointments SET status = 'cancelled', cancel_reason = 'client_request' "
            "WHERE id = :id"
        ),
        {"id": appointment_id},
    )
    last = await db_connection.execute(
        text(
            "SELECT actor_type::text, actor_id, channel::text FROM appointment_events "
            "WHERE appointment_id = :id ORDER BY created_at DESC LIMIT 1"
        ),
        {"id": appointment_id},
    )
    assert last.one() == ("api_key", "key-1", "chat")


async def test_T_P1_11_capacity_trigger_works_under_rls(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    await _as_api(db_connection, company_a.company_id)
    desk = await factories.create_resource(db_connection, company_a.company_id, capacity=2)
    for _ in range(2):
        await factories.insert_appointment(
            db_connection,
            company_a.company_id,
            company_a.service_id,
            desk,
            company_a.client_id,
            T10,
            T10 + timedelta(minutes=30),
        )
    with pytest.raises(DBAPIError) as caught:
        async with db_connection.begin_nested():
            await factories.insert_appointment(
                db_connection,
                company_a.company_id,
                company_a.service_id,
                desk,
                company_a.client_id,
                T10,
                T10 + timedelta(minutes=30),
            )
    assert factories.sqlstate(caught.value) == "23P01"


async def test_T_P1_11_expire_holds_only_touches_own_company(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    await factories.insert_appointment(
        db_connection,
        company_a.company_id,
        company_a.service_id,
        company_a.resource_id,
        company_a.client_id,
        T10 + timedelta(hours=1),
        T10 + timedelta(hours=2),
        "held",
        hold_purpose="client",
        hold_expires_at=T10,
    )
    company_b = await factories.create_company(db_connection)
    await _as_api(db_connection, company_b)
    assert await db_connection.scalar(text("SELECT expire_holds(NULL, :now)"), {"now": T10}) == 0


async def test_T_P1_11_platform_role_sees_all_companies_and_events(
    db_connection: AsyncConnection, company_a: Tenant
) -> None:
    await factories.create_company(db_connection)
    await db_connection.execute(text("SET LOCAL ROLE app_platform"))
    assert await db_connection.scalar(text("SELECT count(*) FROM companies")) >= 2
    assert (
        await db_connection.scalar(
            text("SELECT count(*) FROM security_events WHERE event_type = 'probe'")
        )
        == 2
    )
