"""T-P1-13: the database and repository enforce client identity (BR-07, SPEC 11.2)."""

from collections.abc import AsyncIterator

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from appointments.db.repositories.clients import ClientRepository
from appointments.domain.clients import ClientContact
from tests.integration import factories
from tests.integration.conftest import Tenant

CHECK_VIOLATION = "23514"
UNIQUE_VIOLATION = "23505"


@pytest.fixture
async def session(db_connection: AsyncConnection) -> AsyncIterator[AsyncSession]:
    async with AsyncSession(
        bind=db_connection, join_transaction_mode="create_savepoint", expire_on_commit=False
    ) as session:
        yield session


async def _db_rejects(conn: AsyncConnection, t: Tenant, state: str, phone: str | None) -> None:
    with pytest.raises(DBAPIError) as caught:
        async with conn.begin_nested():
            await factories.create_client(conn, t.company_id, phone_e164=phone)
    assert factories.sqlstate(caught.value) == state, caught.value


async def test_T_P1_13_database_requires_phone_or_email(
    db_connection: AsyncConnection, tenant: Tenant
) -> None:
    await _db_rejects(db_connection, tenant, CHECK_VIOLATION, phone=None)


@pytest.mark.parametrize("phone", ["0722123456", "+40 722 123 456", "+0722123456", "40722123456"])
async def test_T_P1_13_database_rejects_non_e164_phone(
    db_connection: AsyncConnection, tenant: Tenant, phone: str
) -> None:
    await _db_rejects(db_connection, tenant, CHECK_VIOLATION, phone=phone)


async def test_T_P1_13_repository_stores_validated_contact(
    session: AsyncSession, tenant: Tenant
) -> None:
    repo = ClientRepository(session)
    client = await repo.add(
        tenant.company_id,
        ClientContact.create(phone="+40722000111", email="ana@example.eu"),
        name="Ana",
        language="ro",
    )
    assert client.id is not None
    found = await repo.find_by_phone(tenant.company_id, "+40722000111")
    assert found is not None
    assert found.id == client.id
    assert found.email == "ana@example.eu"
    by_email = await repo.find_by_email(tenant.company_id, "ANA@example.eu")  # citext
    assert by_email is not None
    assert by_email.id == client.id


async def test_T_P1_13_phone_and_email_unique_per_company(
    session: AsyncSession, db_connection: AsyncConnection, tenant: Tenant
) -> None:
    repo = ClientRepository(session)
    await repo.add(tenant.company_id, ClientContact.create(phone="+40722000222", email=None))
    with pytest.raises(DBAPIError) as caught:
        await repo.add(tenant.company_id, ClientContact.create(phone="+40722000222", email=None))
    assert factories.sqlstate(caught.value) == UNIQUE_VIOLATION

    other_company = await factories.create_company(db_connection)
    await repo.add(other_company, ClientContact.create(phone="+40722000222", email=None))
    assert await repo.find_by_phone(other_company, "+40722000999") is None
