"""Platform API (SPEC 10.2 Platform, Flow E 2-3, BR-19, BR-20): T-P2-30, T-P2-31, T-P2-32."""

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from appointments.domain.companies import may_send_messages
from tests.api.conftest import ApiTenant, bearer, security_events
from tests.fakes.clock import FakeClock
from tests.fakes.identity_provider import FakeIdentityProvider

NEW_COMPANY = {
    "name": "Acme Clinic",
    "slug": "acme-clinic",
    "time_zone": "Europe/Bucharest",
    "default_language": "ro",
    "admin_email": "ana@acme-clinic.eu",
}


async def _create(
    api: httpx.AsyncClient, headers: dict[str, str], **overrides: Any
) -> httpx.Response:
    return await api.post(
        "/v1/platform/companies", headers=headers, json={**NEW_COMPANY, **overrides}
    )


# --- T-P2-30 ------------------------------------------------------------------------------


async def test_T_P2_30_create_company_with_organization_and_first_admin_invitation(
    api: httpx.AsyncClient,
    platform_headers: dict[str, str],
    idp: FakeIdentityProvider,
    db_connection: Any,
) -> None:
    response = await _create(api, platform_headers)
    assert response.status_code == 201, response.text
    company = response.json()
    assert company["slug"] == "acme-clinic"
    assert company["status"] == "active"

    assert idp.call_names() == ["create_organization", "invite_user"]
    org_id = company["idp_organization_id"]
    assert idp.organizations[org_id] == {"name": "Acme Clinic", "alias": "acme-clinic"}
    invited = idp.by_email("ana@acme-clinic.eu")
    assert invited.roles == {"company_admin"}
    assert invited.organizations == {org_id}

    user = (
        await db_connection.execute(
            text("SELECT * FROM company_users WHERE company_id = :c"), {"c": company["id"]}
        )
    ).one()
    assert (user.email, user.roles, user.status, user.idp_subject) == (
        "ana@acme-clinic.eu",
        ["company_admin"],
        "invited",
        invited.id,
    )
    assert user.invited_at is not None


async def test_T_P2_30_creation_writes_security_events(
    api: httpx.AsyncClient, platform_headers: dict[str, str], db_connection: Any
) -> None:
    company = (await _create(api, platform_headers)).json()
    created = await security_events(db_connection, "company_created")
    invited = await security_events(db_connection, "user_invited")
    assert len(created) == 1
    assert len(invited) == 1
    for event in (*created, *invited):
        assert str(event.company_id) == company["id"]
        assert (event.actor_type, event.actor_id, event.outcome) == (
            "platform_admin",
            "ops-admin-1",
            "success",
        )
        assert event.source_ip is not None
    assert "ana@acme-clinic.eu" not in str(invited[0].detail)  # ids, not emails


async def test_T_P2_30_duplicate_slug_is_409_and_touches_no_idp(
    api: httpx.AsyncClient, platform_headers: dict[str, str], idp: FakeIdentityProvider
) -> None:
    assert (await _create(api, platform_headers)).status_code == 201
    calls = len(idp.calls)
    response = await _create(api, platform_headers, admin_email="other@acme.eu")
    assert response.status_code == 409
    assert response.json()["code"] == "already_exists"
    assert len(idp.calls) == calls


async def test_T_P2_30_idp_failure_leaves_no_company(
    api: httpx.AsyncClient,
    platform_headers: dict[str, str],
    idp: FakeIdentityProvider,
    db_connection: Any,
) -> None:
    idp.fail = True
    response = await _create(api, platform_headers)
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    count = await db_connection.scalar(
        text("SELECT count(*) FROM companies WHERE slug = 'acme-clinic'")
    )
    assert count == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"slug": "Acme Clinic"},
        {"slug": "-acme"},
        {"slug": ""},
        {"admin_email": "not-an-email"},
        {"time_zone": "Nowhere/City"},
        {"default_language": "Romanian"},
        {"name": ""},
        {"unexpected": True},
    ],
)
async def test_T_P2_30_invalid_company_payload_is_422(
    api: httpx.AsyncClient, platform_headers: dict[str, str], overrides: dict[str, Any]
) -> None:
    response = await _create(api, platform_headers, **overrides)
    assert response.status_code == 422
    assert response.json()["code"] == "invalid_request"


async def test_T_P2_30_platform_admin_invites_an_additional_company_admin(
    api: httpx.AsyncClient,
    platform_headers: dict[str, str],
    idp: FakeIdentityProvider,
    db_connection: Any,
) -> None:
    company = (await _create(api, platform_headers)).json()
    response = await api.post(
        f"/v1/platform/companies/{company['id']}/admins",
        headers=platform_headers,
        json={"email": "bogdan@acme-clinic.eu"},
    )
    assert response.status_code == 201, response.text
    assert response.json()["roles"] == ["company_admin"]
    assert response.json()["status"] == "invited"
    assert idp.by_email("bogdan@acme-clinic.eu").organizations == {company["idp_organization_id"]}
    assert len(await security_events(db_connection, "user_invited")) == 2
    again = await api.post(
        f"/v1/platform/companies/{company['id']}/admins",
        headers=platform_headers,
        json={"email": "bogdan@acme-clinic.eu"},
    )
    assert again.status_code == 409
    assert again.json()["code"] == "already_exists"


# --- T-P2-31 ------------------------------------------------------------------------------


async def test_T_P2_31_suspend_and_reactivate_write_security_events(
    api: httpx.AsyncClient,
    platform_headers: dict[str, str],
    tenant_a: ApiTenant,
    db_connection: Any,
    clock: FakeClock,
) -> None:
    key = await tenant_a.api_key()
    path = f"/v1/platform/companies/{tenant_a.company_id}"

    suspended = await api.post(
        f"{path}/suspend", headers=platform_headers, json={"reason": "unpaid invoices"}
    )
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["status"] == "suspended"
    assert suspended.json()["suspended_reason"] == "unpaid invoices"
    assert suspended.json()["suspended_at"] is not None
    assert (await api.get("/v1/me", headers=bearer(key))).json()["code"] == "company_suspended"

    again = await api.post(f"{path}/suspend", headers=platform_headers, json={"reason": "x"})
    assert again.status_code == 200  # already suspended: no change, no new event

    clock.advance(timedelta(minutes=5))
    reactivated = await api.post(
        f"{path}/reactivate", headers=platform_headers, json={"reason": "paid"}
    )
    assert reactivated.status_code == 200
    assert reactivated.json()["status"] == "active"
    assert reactivated.json()["suspended_at"] is None
    assert (await api.get("/v1/me", headers=bearer(key))).status_code == 200

    events = await security_events(db_connection)
    types = [e.event_type for e in events if e.company_id == tenant_a.company_id]
    assert types == ["company_suspended", "company_reactivated"]
    assert events[0].detail == {"reason": "unpaid invoices"}


async def test_T_P2_31_suspend_requires_a_reason(
    api: httpx.AsyncClient, platform_headers: dict[str, str], tenant_a: ApiTenant
) -> None:
    response = await api.post(
        f"/v1/platform/companies/{tenant_a.company_id}/suspend", headers=platform_headers, json={}
    )
    assert response.status_code == 422


def test_T_P2_31_worker_jobs_send_nothing_for_a_suspended_company() -> None:
    assert may_send_messages("active") is True
    assert may_send_messages("suspended") is False


# --- T-P2-32 ------------------------------------------------------------------------------


async def test_T_P2_32_platform_admin_lists_all_companies(
    api: httpx.AsyncClient,
    platform_headers: dict[str, str],
    tenant_a: ApiTenant,
    tenant_b: ApiTenant,
) -> None:
    await _create(api, platform_headers)
    ids: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        page = (
            await api.get("/v1/platform/companies", headers=platform_headers, params=params)
        ).json()
        ids += [c["id"] for c in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert {str(tenant_a.company_id), str(tenant_b.company_id)} <= set(ids)
    assert len(ids) == len(set(ids)) >= 3


async def test_T_P2_32_platform_admin_reads_and_updates_a_company(
    api: httpx.AsyncClient, platform_headers: dict[str, str], tenant_a: ApiTenant
) -> None:
    path = f"/v1/platform/companies/{tenant_a.company_id}"
    assert (await api.get(path, headers=platform_headers)).json()["id"] == str(tenant_a.company_id)
    patched = await api.patch(
        path, headers=platform_headers, json={"name": "Renamed", "time_zone": "Europe/Paris"}
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "Renamed"
    assert patched.json()["time_zone"] == "Europe/Paris"
    bad = await api.patch(path, headers=platform_headers, json={"slug": "new"})
    assert bad.status_code == 422
    unknown = f"/v1/platform/companies/{uuid.uuid4()}"
    assert (await api.get(unknown, headers=platform_headers)).status_code == 404
    assert (
        await api.post(f"{unknown}/suspend", headers=platform_headers, json={"reason": "x"})
    ).status_code == 404


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/v1/platform/companies"),
        ("POST", "/v1/platform/companies"),
        ("GET", "/v1/platform/security-events"),
    ],
)
async def test_T_P2_32_company_principals_get_403_on_platform_routes(
    api: httpx.AsyncClient, tenant_a: ApiTenant, method: str, path: str
) -> None:
    key = await tenant_a.api_key(("admin", "staff", "booking", "conversation"))
    for headers in (tenant_a.headers(), bearer(key)):
        response = await api.request(method, path, headers=headers, json=NEW_COMPANY)
        assert response.status_code == 403
        assert response.json()["code"] == "insufficient_scope"
