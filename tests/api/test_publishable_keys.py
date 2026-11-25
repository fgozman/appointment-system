"""T-P2-40: publishable keys need an allowed Origin and have a stricter rate limit."""

from datetime import timedelta

import httpx
import pytest

from tests.api.conftest import ApiTenant, bearer
from tests.fakes.clock import FakeClock

ORIGIN = "https://widget.clinic.eu"


@pytest.fixture
async def publishable(tenant_a: ApiTenant) -> str:
    return await tenant_a.api_key(("conversation",), kind="publishable", allowed_origins=[ORIGIN])


@pytest.mark.parametrize(
    "origin", [None, "https://evil.example", "http://widget.clinic.eu", "null"]
)
async def test_T_P2_40_publishable_key_without_allowed_origin_is_403(
    api: httpx.AsyncClient, publishable: str, origin: str | None
) -> None:
    headers = bearer(publishable) | ({"Origin": origin} if origin else {})
    response = await api.get("/v1/me", headers=headers)
    assert response.status_code == 403
    assert response.json()["code"] == "origin_not_allowed"


async def test_T_P2_40_publishable_key_with_allowed_origin_works(
    api: httpx.AsyncClient, publishable: str
) -> None:
    response = await api.get("/v1/me", headers=bearer(publishable) | {"Origin": ORIGIN.upper()})
    assert response.status_code == 200


async def test_T_P2_40_secret_keys_do_not_need_an_origin(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = await tenant_a.api_key(("booking",))
    assert (await api.get("/v1/me", headers=bearer(key))).status_code == 200


async def _burst(api: httpx.AsyncClient, headers: dict[str, str], n: int) -> list[int]:
    return [(await api.get("/v1/me", headers=headers)).status_code for _ in range(n)]


async def test_T_P2_40_publishable_keys_allow_60_requests_a_minute(
    api: httpx.AsyncClient, publishable: str, clock: FakeClock
) -> None:
    headers = bearer(publishable) | {"Origin": ORIGIN}
    statuses = await _burst(api, headers, 61)
    assert statuses[:60] == [200] * 60
    assert statuses[60] == 429
    limited = await api.get("/v1/me", headers=headers)
    assert limited.json()["code"] == "rate_limited"
    assert 1 <= int(limited.headers["Retry-After"]) <= 60
    clock.advance(timedelta(seconds=int(limited.headers["Retry-After"])))
    assert (await api.get("/v1/me", headers=headers)).status_code == 200


async def test_T_P2_40_secret_keys_allow_600_requests_a_minute(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    headers = bearer(await tenant_a.api_key(("booking",)))
    statuses = await _burst(api, headers, 601)
    assert statuses.count(200) == 600
    assert statuses[-1] == 429


async def test_T_P2_40_limits_are_per_key(
    api: httpx.AsyncClient, tenant_a: ApiTenant, publishable: str
) -> None:
    other = await tenant_a.api_key(("conversation",), kind="publishable", allowed_origins=[ORIGIN])
    await _burst(api, bearer(publishable) | {"Origin": ORIGIN}, 61)
    assert (await api.get("/v1/me", headers=bearer(other) | {"Origin": ORIGIN})).status_code == 200
