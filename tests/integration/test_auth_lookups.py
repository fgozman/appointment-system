"""Auth lookups that run before a tenant is known (SPEC 11.4, decided in Phase 2).

RLS hides every tenant row from `app_api` until `app.company_id` is set, but the company
is only known after the credential is resolved. SECURITY DEFINER functions answer exactly
the questions authentication needs and nothing else.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.domain.api_keys import generate_api_key
from tests.fakes.random import FakeRandomSource
from tests.integration import factories

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
INSUFFICIENT_PRIVILEGE = "42501"


async def _as(conn: AsyncConnection, role: str) -> None:
    await conn.execute(text(f"SET LOCAL ROLE {role}"))


async def test_T_P2_24_organization_resolves_to_company_without_tenant_context(
    db_connection: AsyncConnection,
) -> None:
    company = await factories.create_company(db_connection, idp_organization_id="org-a")
    await _as(db_connection, "app_api")
    assert await db_connection.scalar(text("SELECT count(*) FROM companies")) == 0  # RLS
    row = (
        await db_connection.execute(text("SELECT * FROM auth_company_by_organization('org-a')"))
    ).one()
    assert (row.company_id, row.status) == (company, "active")
    unknown = await db_connection.execute(
        text("SELECT * FROM auth_company_by_organization('org-unknown')")
    )
    assert unknown.all() == []


async def test_T_P2_33_first_seen_invited_user_becomes_active(
    db_connection: AsyncConnection,
) -> None:
    company = await factories.create_company(db_connection)
    user = await factories.create_company_user(
        db_connection, company, ("staff",), idp_subject="sub-1", status="invited"
    )
    await _as(db_connection, "app_api")
    row = (
        await db_connection.execute(
            text("SELECT * FROM auth_company_user(:c, 'sub-1', :now)"), {"c": company, "now": NOW}
        )
    ).one()
    assert (row.user_id, row.status, row.roles) == (user, "active", ["staff"])
    await db_connection.execute(text("RESET ROLE"))
    stored = (
        await db_connection.execute(
            text("SELECT status, last_seen_at FROM company_users WHERE id = :u"), {"u": user}
        )
    ).one()
    assert (stored.status, stored.last_seen_at) == ("active", NOW)


async def test_T_P2_28_disabled_user_stays_disabled_and_is_not_touched(
    db_connection: AsyncConnection,
) -> None:
    company = await factories.create_company(db_connection)
    await factories.create_company_user(
        db_connection, company, idp_subject="sub-2", status="disabled"
    )
    await _as(db_connection, "app_api")
    row = (
        await db_connection.execute(
            text("SELECT * FROM auth_company_user(:c, 'sub-2', :now)"), {"c": company, "now": NOW}
        )
    ).one()
    assert row.status == "disabled"
    await db_connection.execute(text("RESET ROLE"))
    assert (
        await db_connection.scalar(
            text("SELECT last_seen_at FROM company_users WHERE idp_subject = 'sub-2'")
        )
        is None
    )


async def test_T_P2_24_user_of_another_company_is_not_found(
    db_connection: AsyncConnection,
) -> None:
    company_a = await factories.create_company(db_connection)
    company_b = await factories.create_company(db_connection)
    await factories.create_company_user(db_connection, company_a, idp_subject="sub-3")
    await _as(db_connection, "app_api")
    rows = await db_connection.execute(
        text("SELECT * FROM auth_company_user(:c, 'sub-3', :now)"), {"c": company_b, "now": NOW}
    )
    assert rows.all() == []


async def test_T_P2_01_api_key_resolves_by_key_id_without_tenant_context(
    db_connection: AsyncConnection,
) -> None:
    company = await factories.create_company(db_connection)
    creator = await factories.create_company_user(db_connection, company)
    key = generate_api_key(FakeRandomSource(seed=7), "secret")
    key_row = await factories.create_api_key(
        db_connection, company, creator, key.key_id, key.key_hash, ("booking",)
    )
    await _as(db_connection, "app_api")
    assert await db_connection.scalar(text("SELECT count(*) FROM api_keys")) == 0  # RLS
    row = (
        await db_connection.execute(text("SELECT * FROM auth_api_key(:k)"), {"k": key.key_id})
    ).one()
    assert row.api_key_id == key_row
    assert row.company_id == company
    assert bytes(row.key_hash) == key.key_hash
    assert row.scopes == ["booking"]
    assert row.kind == "secret"
    assert row.company_status == "active"
    assert row.revoked_at is None


@pytest.mark.parametrize("role", ["app_platform", "app_readonly", "app_jobs"])
@pytest.mark.parametrize(
    "call",
    [
        "auth_company_by_organization('x')",
        "auth_company_user(gen_random_uuid(), 'x', now())",
        "auth_api_key('x')",
    ],
)
async def test_T_P2_25_auth_lookups_are_executable_only_by_app_api(
    db_connection: AsyncConnection, role: str, call: str
) -> None:
    await _as(db_connection, role)
    with pytest.raises(DBAPIError) as error:
        async with db_connection.begin_nested():
            await db_connection.execute(text(f"SELECT * FROM {call}"))
    assert factories.sqlstate(error.value) == INSUFFICIENT_PRIVILEGE


async def test_T_P2_05_idempotency_keys_are_isolated_per_company(
    db_connection: AsyncConnection,
) -> None:
    company_a = await factories.create_company(db_connection)
    company_b = await factories.create_company(db_connection)
    key = uuid.uuid4()
    await _as(db_connection, "app_api")
    for company in (company_a, company_b):  # same key in two companies is fine
        await db_connection.execute(
            text("SELECT set_config('app.company_id', :c, true)"), {"c": str(company)}
        )
        await db_connection.execute(
            text(
                "INSERT INTO idempotency_keys (company_id, key, method, path, request_hash, "
                "response_status, response_body, created_at) VALUES "
                "(:c, :k, 'POST', '/v1/x', :h, 201, '{}', :now)"
            ),
            {"c": company, "k": key, "h": b"\x00" * 32, "now": NOW},
        )
    visible = await db_connection.scalar(text("SELECT count(*) FROM idempotency_keys"))
    assert visible == 1
    with pytest.raises(DBAPIError):
        async with db_connection.begin_nested():
            await db_connection.execute(
                text(
                    "INSERT INTO idempotency_keys (company_id, key, method, path, request_hash, "
                    "response_status, response_body, created_at) VALUES "
                    "(:c, :k, 'POST', '/v1/x', :h, 201, '{}', :now)"
                ),
                {"c": company_a, "k": uuid.uuid4(), "h": b"\x00" * 32, "now": NOW},
            )


async def test_T_P2_05_idempotency_key_unique_per_company(db_connection: AsyncConnection) -> None:
    company = await factories.create_company(db_connection)
    key = uuid.uuid4()
    insert = text(
        "INSERT INTO idempotency_keys (company_id, key, method, path, request_hash, "
        "response_status, response_body, created_at) VALUES "
        "(:c, :k, 'POST', '/v1/x', :h, 201, '{}', :now)"
    )
    params = {"c": company, "k": key, "h": b"\x00" * 32, "now": NOW - timedelta(hours=1)}
    await db_connection.execute(insert, params)
    with pytest.raises(DBAPIError) as error:
        async with db_connection.begin_nested():
            await db_connection.execute(insert, params)
    assert factories.sqlstate(error.value) == "23505"


@pytest.mark.parametrize(
    "function",
    [
        "inbound_open_session(text, channel)",
        "inbound_open_offers(text)",
        "inbound_client_company(text)",
    ],
)
async def test_T_P8_12_inbound_lookups_only_for_app_api(
    db_connection: AsyncConnection, function: str
) -> None:
    for role, allowed in (("app_api", True), ("app_jobs", False), ("app_platform", False)):
        granted = await db_connection.scalar(
            text("SELECT has_function_privilege(:r, :f, 'EXECUTE')"), {"r": role, "f": function}
        )
        assert granted is allowed, role
