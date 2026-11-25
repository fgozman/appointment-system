"""T-P2-05: `Idempotency-Key` on creating POSTs (SPEC 10.1)."""

import uuid
from datetime import timedelta

import httpx
from sqlalchemy import text

from tests.api.conftest import ApiTenant
from tests.fakes.clock import FakeClock

PATH = "/v1/service-categories"


def _with_key(tenant: ApiTenant, key: str) -> dict[str, str]:
    return {**tenant.headers(), "Idempotency-Key": key}


async def _count(tenant: ApiTenant) -> int:
    count = await tenant.conn.scalar(
        text("SELECT count(*) FROM service_categories WHERE company_id = :c"),
        {"c": tenant.company_id},
    )
    return int(count or 0)


async def test_T_P2_05_same_key_and_body_returns_the_stored_response(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = str(uuid.uuid4())
    first = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "Consultations"})
    assert first.status_code == 201, first.text
    second = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "Consultations"})
    assert second.status_code == 201
    assert second.json() == first.json()
    assert await _count(tenant_a) == 1


async def test_T_P2_05_same_key_different_body_is_idempotency_mismatch(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = str(uuid.uuid4())
    await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "Consultations"})
    response = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "Other"})
    assert response.status_code == 422
    assert response.json()["code"] == "idempotency_mismatch"
    assert await _count(tenant_a) == 1


async def test_T_P2_05_body_comparison_ignores_formatting_and_key_order(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = str(uuid.uuid4())
    headers = {**_with_key(tenant_a, key), "Content-Type": "application/json"}
    first = await api.post(PATH, headers=headers, content=b'{"name":"A","sort_order":2}')
    second = await api.post(PATH, headers=headers, content=b'{ "sort_order": 2,\n "name": "A" }')
    assert second.json() == first.json()


async def test_T_P2_05_without_a_key_every_post_creates(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    for _ in range(2):
        response = await api.post(PATH, headers=tenant_a.headers(), json={"name": "Same"})
        assert response.status_code == 201
    assert await _count(tenant_a) == 2


async def test_T_P2_05_keys_expire_after_24_hours(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock
) -> None:
    key = str(uuid.uuid4())
    first = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "A"})
    clock.advance(timedelta(hours=23, minutes=59))
    again = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "A"})
    assert again.json() == first.json()
    clock.advance(timedelta(minutes=1))
    later = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "B"})
    assert later.status_code == 201
    assert later.json()["id"] != first.json()["id"]


async def test_T_P2_05_keys_are_scoped_to_the_company(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    key = str(uuid.uuid4())
    a = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "A"})
    b = await api.post(PATH, headers=_with_key(tenant_b, key), json={"name": "B"})
    assert b.status_code == 201
    assert b.json()["id"] != a.json()["id"]
    assert b.json()["name"] == "B"


async def test_T_P2_05_invalid_requests_are_not_stored(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = str(uuid.uuid4())
    invalid = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": ""})
    assert invalid.status_code == 422
    valid = await api.post(PATH, headers=_with_key(tenant_a, key), json={"name": "Fixed"})
    assert valid.status_code == 201


async def test_T_P2_05_key_must_be_a_uuid(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    response = await api.post(PATH, headers=_with_key(tenant_a, "abc"), json={"name": "A"})
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"
