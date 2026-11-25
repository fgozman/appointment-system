"""T-P2-03: one company cannot read another's data; the guard is row-level security."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.services import catalogue
from tests.api.conftest import ApiTenant, bearer
from tests.api.database import SharedConnectionDatabase
from tests.integration import factories


@pytest.fixture
async def service_of_b(tenant_b: ApiTenant) -> str:
    return str(await factories.create_service(tenant_b.conn, tenant_b.company_id, name="Cardio"))


async def test_T_P2_03_owner_reads_its_service(
    api: httpx.AsyncClient, tenant_b: ApiTenant, service_of_b: str
) -> None:
    response = await api.get(f"/v1/services/{service_of_b}", headers=tenant_b.headers())
    assert response.status_code == 200, response.text
    assert response.json()["name"] == "Cardio"
    assert response.json()["slot_type"] == "interval"


async def test_T_P2_03_other_companys_token_gets_404(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant, service_of_b: str
) -> None:
    response = await api.get(f"/v1/services/{service_of_b}", headers=tenant_a.headers())
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


async def test_T_P2_03_other_companys_key_gets_404(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant, service_of_b: str
) -> None:
    key = await tenant_a.api_key(("booking",))
    response = await api.get(f"/v1/services/{service_of_b}", headers=bearer(key))
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


async def test_T_P2_03_unknown_service_is_404_and_bad_id_is_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    unknown = "00000000-0000-4000-8000-000000000000"
    assert (await api.get(f"/v1/services/{unknown}", headers=tenant_a.headers())).status_code == 404
    response = await api.get("/v1/services/not-a-uuid", headers=tenant_a.headers())
    assert response.status_code == 422


async def test_T_P2_03_isolation_comes_from_rls_not_from_a_query_filter(
    db_connection: AsyncConnection, tenant_a: ApiTenant, tenant_b: ApiTenant, service_of_b: str
) -> None:
    import uuid

    service_id = uuid.UUID(service_of_b)
    # Without RLS (test superuser) the same query finds the row ...
    assert await catalogue.get_service(db_connection, service_id) is not None
    database = SharedConnectionDatabase(db_connection)
    # ... as app_api with company A's context it does not; with B's it does.
    async with database.tenant(tenant_a.company_id) as conn:
        assert await catalogue.get_service(conn, service_id) is None
    async with database.tenant(tenant_b.company_id) as conn:
        assert await catalogue.get_service(conn, service_id) is not None
