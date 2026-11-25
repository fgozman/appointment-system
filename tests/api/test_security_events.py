"""T-P2-41: security events for every BR-24 case; companies see only their own."""

from datetime import timedelta
from typing import Any

import httpx

from tests.api.conftest import NOW, ApiTenant, bearer, security_events
from tests.fakes.clock import FakeClock
from tests.fakes.identity_provider import FakeIdentityProvider


async def test_T_P2_41_use_of_a_revoked_key_is_recorded(
    api: httpx.AsyncClient, tenant_a: ApiTenant, db_connection: Any
) -> None:
    key = await tenant_a.api_key(revoked_at=NOW - timedelta(hours=1))
    await api.get("/v1/me", headers=bearer(key))
    (event,) = await security_events(db_connection, "api_key_revoked_used")
    assert event.company_id == tenant_a.company_id
    assert (event.actor_type, event.outcome) == ("api_key", "failure")
    assert str(event.source_ip) == "127.0.0.1"


async def test_T_P2_41_use_of_an_expired_key_is_recorded(
    api: httpx.AsyncClient, tenant_a: ApiTenant, db_connection: Any
) -> None:
    key = await tenant_a.api_key(expires_at=NOW - timedelta(seconds=1))
    await api.get("/v1/me", headers=bearer(key))
    (event,) = await security_events(db_connection, "api_key_expired_used")
    assert (event.company_id, event.outcome) == (tenant_a.company_id, "failure")


async def test_T_P2_41_repeated_failures_from_one_source_write_one_event(
    api: httpx.AsyncClient, db_connection: Any, clock: FakeClock
) -> None:
    for _ in range(9):
        await api.get("/v1/me", headers=bearer("garbage"))
    assert await security_events(db_connection, "repeated_authentication_failures") == []
    await api.get("/v1/me", headers=bearer("garbage"))
    (event,) = await security_events(db_connection, "repeated_authentication_failures")
    assert event.company_id is None
    assert (event.actor_type, event.outcome) == ("system", "failure")
    assert event.detail == {"failures": 10, "window_seconds": 300}
    assert str(event.source_ip) == "127.0.0.1"


async def test_T_P2_41_failures_spread_over_more_than_5_minutes_are_not_reported(
    api: httpx.AsyncClient, db_connection: Any, clock: FakeClock
) -> None:
    for _ in range(10):
        await api.get("/v1/me", headers={})  # missing credentials count too
        clock.advance(timedelta(seconds=34))
    assert await security_events(db_connection, "repeated_authentication_failures") == []


async def test_T_P2_41_every_br24_case_is_recorded(
    api: httpx.AsyncClient,
    tenant_a: ApiTenant,
    platform_headers: dict[str, str],
    idp: FakeIdentityProvider,
    db_connection: Any,
) -> None:
    company = (
        await api.post(
            "/v1/platform/companies",
            headers=platform_headers,
            json={"name": "B", "slug": "b-co", "default_language": "en", "admin_email": "a@b.eu"},
        )
    ).json()
    base = f"/v1/platform/companies/{company['id']}"
    await api.post(f"{base}/suspend", headers=platform_headers, json={"reason": "r"})
    await api.post(f"{base}/reactivate", headers=platform_headers, json={})

    user = (
        await api.post(
            "/v1/users", headers=tenant_a.headers(), json={"email": "s@a.eu", "roles": ["staff"]}
        )
    ).json()
    await api.patch(
        f"/v1/users/{user['id']}", headers=tenant_a.headers(), json={"roles": ["company_admin"]}
    )
    await api.patch(
        f"/v1/users/{user['id']}", headers=tenant_a.headers(), json={"status": "disabled"}
    )

    key = (
        await api.post(
            "/v1/api-keys",
            headers=tenant_a.headers(),
            json={"name": "k", "kind": "secret", "scopes": ["booking"]},
        )
    ).json()
    new = (
        await api.post(
            f"/v1/api-keys/{key['id']}/rotate", headers=tenant_a.headers(), json={"grace_hours": 0}
        )
    ).json()
    await api.get("/v1/me", headers=bearer(key["key"]))  # expired by the rotation
    await api.delete(f"/v1/api-keys/{new['id']}", headers=tenant_a.headers())
    await api.get("/v1/me", headers=bearer(new["key"]))  # revoked
    for _ in range(10):
        await api.get("/v1/me", headers=bearer("garbage"))

    types = {e.event_type for e in await security_events(db_connection)}
    assert types >= {
        "company_created",
        "company_suspended",
        "company_reactivated",
        "user_invited",
        "user_roles_changed",
        "user_disabled",
        "api_key_created",
        "api_key_rotated",
        "api_key_revoked",
        "api_key_expired_used",
        "api_key_revoked_used",
        "repeated_authentication_failures",
    }


async def _event_ids(
    api: httpx.AsyncClient, path: str, headers: dict[str, str], **params: Any
) -> list[str]:
    response = await api.get(path, headers=headers, params=params)
    assert response.status_code == 200, response.text
    return [e["company_id"] for e in response.json()["items"]]


async def test_T_P2_41_companies_see_only_their_own_platform_sees_all(
    api: httpx.AsyncClient,
    tenant_a: ApiTenant,
    tenant_b: ApiTenant,
    platform_headers: dict[str, str],
    clock: FakeClock,
) -> None:
    for tenant in (tenant_a, tenant_b):
        await api.post(
            "/v1/api-keys",
            headers=tenant.headers(),
            json={"name": "k", "kind": "secret", "scopes": ["booking"]},
        )
        clock.advance(timedelta(seconds=1))
    for _ in range(10):
        await api.get("/v1/me", headers=bearer("garbage"))  # platform-level event

    a = str(tenant_a.company_id)
    b = str(tenant_b.company_id)
    assert set(await _event_ids(api, "/v1/security-events", tenant_a.headers())) == {a}
    assert set(await _event_ids(api, "/v1/security-events", tenant_b.headers())) == {b}

    everything = await _event_ids(api, "/v1/platform/security-events", platform_headers)
    assert {a, b, None} <= set(everything)
    only_a = await _event_ids(api, "/v1/platform/security-events", platform_headers, company_id=a)
    assert set(only_a) == {a}
    created = await api.get(
        "/v1/platform/security-events",
        headers=platform_headers,
        params={"event_type": "api_key_created", "limit": 1},
    )
    page = created.json()
    assert [e["company_id"] for e in page["items"]] == [b]  # newest first
    second = await api.get(
        "/v1/platform/security-events",
        headers=platform_headers,
        params={"event_type": "api_key_created", "limit": 1, "cursor": page["next_cursor"]},
    )
    assert [e["company_id"] for e in second.json()["items"]] == [a]


async def test_T_P2_41_period_filter(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock
) -> None:
    await api.post(
        "/v1/api-keys",
        headers=tenant_a.headers(),
        json={"name": "k", "kind": "secret", "scopes": ["booking"]},
    )
    later = (NOW + timedelta(seconds=1)).isoformat()
    assert await _event_ids(api, "/v1/security-events", tenant_a.headers(), since=later) == []
    assert len(await _event_ids(api, "/v1/security-events", tenant_a.headers(), until=later)) == 1
