"""T-P1-13: the database and the clients service enforce client identity (BR-07, SPEC 11.2)."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.db.tenancy import apply_tenant_context
from appointments.domain.clients import ClientContact
from appointments.services import clients
from tests.integration import factories
from tests.integration.conftest import Tenant

CHECK_VIOLATION = "23514"
UNIQUE_VIOLATION = "23505"


async def _as_api(conn: AsyncConnection, company_id: uuid.UUID) -> None:
    await conn.execute(text("SET LOCAL ROLE app_api"))  # RLS scopes lookups to the company
    await apply_tenant_context(conn, company_id)


async def _db_rejects(conn: AsyncConnection, t: Tenant, state: str, **values: str | None) -> None:
    with pytest.raises(DBAPIError) as caught:
        async with conn.begin_nested():
            await factories.create_client(conn, t.company_id, **values)
    assert factories.sqlstate(caught.value) == state, caught.value


async def test_T_P1_13_database_requires_phone_or_email(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _db_rejects(db_connection, tenant, CHECK_VIOLATION, phone_e164=None)


@pytest.mark.parametrize("phone", ["0722123456", "+40 722 123 456", "+0722123456", "40722123456"])
async def test_T_P1_13_database_rejects_non_e164_phone(
    db_connection: AsyncConnection, tenant: Tenant, phone: str
) -> None:
    await _db_rejects(db_connection, tenant, CHECK_VIOLATION, phone_e164=phone)


async def test_T_P1_13_find_or_create_stores_validated_contact(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _as_api(db_connection, tenant.company_id)
    contact = ClientContact.create(phone="+40722000111", email="ana@example.eu")
    created = await clients.find_or_create(db_connection, tenant.company_id, contact, "Ana")
    assert (created["phone_e164"], created["email"], created["name"]) == (
        "+40722000111",
        "ana@example.eu",
        "Ana",
    )
    again = await clients.find_or_create(db_connection, tenant.company_id, contact, None)
    assert again["id"] == created["id"]
    by_email = await clients.find(db_connection, ClientContact(None, "ANA@example.eu"))  # citext
    assert by_email is not None
    assert by_email["id"] == created["id"]


async def test_T_P1_13_phone_and_email_unique_per_company(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await factories.create_client(db_connection, tenant.company_id, phone_e164="+40722000222")
    await _db_rejects(db_connection, tenant, UNIQUE_VIOLATION, phone_e164="+40722000222")
    await factories.create_client(db_connection, tenant.company_id, email="Dup@example.eu")
    await _db_rejects(db_connection, tenant, UNIQUE_VIOLATION, email="dup@example.eu")  # citext

    other_company = await factories.create_company(db_connection)
    await factories.create_client(db_connection, other_company, phone_e164="+40722000222")
