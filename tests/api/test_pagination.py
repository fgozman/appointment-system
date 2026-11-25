"""T-P2-06: cursor pagination (SPEC 10.1): `cursor` + `limit` (default 50, max 200)."""

import httpx
import pytest

from tests.api.conftest import ApiTenant
from tests.integration import factories


async def _category(tenant: ApiTenant, name: str, sort_order: int) -> None:
    from sqlalchemy import text

    await tenant.conn.execute(
        text("INSERT INTO service_categories (company_id, name, sort_order) VALUES (:c, :n, :s)"),
        {"c": tenant.company_id, "n": name, "s": sort_order},
    )


async def _pages(
    api: httpx.AsyncClient, tenant: ApiTenant, path: str, limit: int
) -> list[list[str]]:
    pages, cursor = [], None
    while True:
        params: dict[str, str | int] = {"limit": limit}
        if cursor:
            params["cursor"] = cursor
        response = await api.get(path, headers=tenant.headers(), params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        pages.append([item["name"] for item in body["items"]])
        cursor = body["next_cursor"]
        if cursor is None:
            return pages


async def test_T_P2_06_pages_cover_everything_once_in_order(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    for i, name in enumerate(["e", "d", "c", "b", "a"]):
        await _category(tenant_a, name, sort_order=i // 2)  # ties broken by id
    pages = await _pages(api, tenant_a, "/v1/service-categories", limit=2)
    assert [len(p) for p in pages] == [2, 2, 1]
    everything = (await api.get("/v1/service-categories", headers=tenant_a.headers())).json()
    assert [n for p in pages for n in p] == [i["name"] for i in everything["items"]]
    assert everything["next_cursor"] is None


async def test_T_P2_06_pagination_is_stable_under_inserts(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    for i in range(4):
        await _category(tenant_a, f"c{i}", sort_order=10 * (i + 1))
    first = (
        await api.get("/v1/service-categories", headers=tenant_a.headers(), params={"limit": 2})
    ).json()
    await _category(tenant_a, "early", sort_order=0)  # sorts before the cursor
    second = (
        await api.get(
            "/v1/service-categories",
            headers=tenant_a.headers(),
            params={"limit": 2, "cursor": first["next_cursor"]},
        )
    ).json()
    assert [i["name"] for i in first["items"]] == ["c0", "c1"]
    assert [i["name"] for i in second["items"]] == ["c2", "c3"]


async def test_T_P2_06_resources_paginate_too(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    for name in ["Table 3", "Table 1", "Table 2"]:
        await factories.create_resource(tenant_a.conn, tenant_a.company_id, name=name)
    pages = await _pages(api, tenant_a, "/v1/resources", limit=2)
    assert pages == [["Table 1", "Table 2"], ["Table 3"]]


@pytest.mark.parametrize("path", ["/v1/service-categories", "/v1/resources"])
@pytest.mark.parametrize("limit", [0, 201, -1])
async def test_T_P2_06_limit_out_of_range_is_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, path: str, limit: int
) -> None:
    response = await api.get(path, headers=tenant_a.headers(), params={"limit": limit})
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


async def test_T_P2_06_limit_200_is_allowed(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    response = await api.get(
        "/v1/service-categories", headers=tenant_a.headers(), params={"limit": 200}
    )
    assert response.status_code == 200


async def test_T_P2_06_default_limit_is_50(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    for i in range(51):
        await _category(tenant_a, f"c{i:02d}", sort_order=i)
    body = (await api.get("/v1/service-categories", headers=tenant_a.headers())).json()
    assert len(body["items"]) == 50
    assert body["next_cursor"] is not None


@pytest.mark.parametrize("cursor", ["garbage", "e30", "WyJ4Il0", "WzEsICJub3QtYS11dWlkIl0"])
async def test_T_P2_06_malformed_cursor_is_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, cursor: str
) -> None:
    response = await api.get(
        "/v1/service-categories", headers=tenant_a.headers(), params={"cursor": cursor}
    )
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"
