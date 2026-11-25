"""Company users (SPEC 10.2, Flow E 5 and 7): T-P2-33, T-P2-34, T-P2-35."""

import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.api.conftest import ApiTenant, bearer, security_events
from tests.fakes.identity_provider import FakeIdentityProvider


async def _user_id(tenant: ApiTenant, subject: str) -> str:
    value = await tenant.conn.scalar(
        text("SELECT id FROM company_users WHERE idp_subject = :s"), {"s": subject}
    )
    return str(value)


async def _invite(
    api: httpx.AsyncClient, tenant: ApiTenant, email: str, roles: list[str]
) -> httpx.Response:
    return await api.post(
        "/v1/users", headers=tenant.headers(), json={"email": email, "roles": roles}
    )


# --- T-P2-33 ------------------------------------------------------------------------------


async def test_T_P2_33_admin_invites_staff_through_the_idp_listed_as_invited(
    api: httpx.AsyncClient, tenant_a: ApiTenant, idp: FakeIdentityProvider, db_connection: Any
) -> None:
    response = await _invite(api, tenant_a, "mara@clinic.eu", ["staff"])
    assert response.status_code == 201, response.text
    user = response.json()
    assert (user["email"], user["roles"], user["status"]) == (
        "mara@clinic.eu",
        ["staff"],
        "invited",
    )
    assert idp.by_email("mara@clinic.eu").organizations == {tenant_a.org_id}
    assert idp.by_email("mara@clinic.eu").roles == {"staff"}

    listing = (await api.get("/v1/users", headers=tenant_a.headers())).json()
    statuses = {u["email"]: u["status"] for u in listing["items"]}
    assert statuses["mara@clinic.eu"] == "invited"
    (event,) = await security_events(db_connection, "user_invited")
    assert event.actor_type == "company_user"
    assert str(event.company_id) == str(tenant_a.company_id)


async def test_T_P2_33_first_valid_token_makes_the_invited_user_active(
    api: httpx.AsyncClient, tenant_a: ApiTenant, idp: FakeIdentityProvider
) -> None:
    await _invite(api, tenant_a, "mara@clinic.eu", ["staff"])
    subject = idp.by_email("mara@clinic.eu").id
    me = await api.get("/v1/me", headers=tenant_a.headers(("staff",), sub=subject))
    assert me.status_code == 200
    listing = (await api.get("/v1/users", headers=tenant_a.headers())).json()
    assert {u["email"]: u["status"] for u in listing["items"]}["mara@clinic.eu"] == "active"


async def test_T_P2_33_duplicate_invitation_is_409(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    await _invite(api, tenant_a, "mara@clinic.eu", ["staff"])
    response = await _invite(api, tenant_a, "MARA@clinic.eu", ["company_admin"])
    assert response.status_code == 409
    assert response.json()["code"] == "already_exists"


@pytest.mark.parametrize(
    "body",
    [
        {"email": "x@y.eu", "roles": []},
        {"email": "x@y.eu", "roles": ["platform_admin"]},
        {"email": "x@y.eu", "roles": ["staff", "staff"]},
        {"email": "nope", "roles": ["staff"]},
        {"email": "x@y.eu"},
    ],
)
async def test_T_P2_33_invalid_invitation_is_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    response = await api.post("/v1/users", headers=tenant_a.headers(), json=body)
    assert response.status_code == 422


async def test_T_P2_33_staff_cannot_manage_users(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    subject = await tenant_a.add_user(("staff",))
    response = await api.get("/v1/users", headers=tenant_a.headers(("staff",), sub=subject))
    assert response.status_code == 403
    assert response.json()["code"] == "insufficient_scope"


async def test_T_P2_33_role_change_and_disable_reach_the_idp_and_write_events(
    api: httpx.AsyncClient, tenant_a: ApiTenant, idp: FakeIdentityProvider, db_connection: Any
) -> None:
    user = (await _invite(api, tenant_a, "mara@clinic.eu", ["staff"])).json()
    subject = idp.by_email("mara@clinic.eu").id
    path = f"/v1/users/{user['id']}"

    promoted = await api.patch(
        path, headers=tenant_a.headers(), json={"roles": ["company_admin", "staff"]}
    )
    assert promoted.status_code == 200, promoted.text
    assert promoted.json()["roles"] == ["company_admin", "staff"]
    assert idp.users[subject].roles == {"company_admin", "staff"}

    disabled = await api.patch(path, headers=tenant_a.headers(), json={"status": "disabled"})
    assert disabled.json()["status"] == "disabled"
    assert idp.users[subject].enabled is False

    enabled = await api.patch(path, headers=tenant_a.headers(), json={"status": "active"})
    assert enabled.json()["status"] == "active"
    assert idp.users[subject].enabled is True

    types = [e.event_type for e in await security_events(db_connection)]
    assert types.count("user_roles_changed") == 1
    assert types.count("user_disabled") == 1
    assert types.count("user_enabled") == 1


async def test_T_P2_33_remove_user_leaves_org_and_is_disabled(
    api: httpx.AsyncClient, tenant_a: ApiTenant, idp: FakeIdentityProvider, db_connection: Any
) -> None:
    user = (await _invite(api, tenant_a, "mara@clinic.eu", ["staff"])).json()
    subject = idp.by_email("mara@clinic.eu").id
    response = await api.delete(f"/v1/users/{user['id']}", headers=tenant_a.headers())
    assert response.status_code == 204
    assert idp.users[subject].organizations == set()
    assert idp.users[subject].enabled is False
    status = await db_connection.scalar(
        text("SELECT status FROM company_users WHERE id = :u"), {"u": user["id"]}
    )
    assert status == "disabled"
    assert len(await security_events(db_connection, "user_removed")) == 1


async def test_T_P2_33_users_of_other_companies_are_404(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    other = await _user_id(tenant_b, tenant_b.admin_subject)
    for method in ("PATCH", "DELETE"):
        response = await api.request(
            method, f"/v1/users/{other}", headers=tenant_a.headers(), json={"roles": ["staff"]}
        )
        assert response.status_code == 404
    unknown = await api.delete(f"/v1/users/{uuid.uuid4()}", headers=tenant_a.headers())
    assert unknown.status_code == 404


async def test_T_P2_33_invited_user_cannot_be_activated_by_hand(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    user = (await _invite(api, tenant_a, "mara@clinic.eu", ["staff"])).json()
    response = await api.patch(
        f"/v1/users/{user['id']}", headers=tenant_a.headers(), json={"status": "active"}
    )
    assert response.status_code == 409
    assert response.json()["code"] == "invalid_transition"


# --- T-P2-34 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "body"),
    [
        ("DELETE", None),
        ("PATCH", {"status": "disabled"}),
        ("PATCH", {"roles": ["staff"]}),
    ],
)
async def test_T_P2_34_last_active_admin_cannot_be_removed_disabled_or_demoted(
    api: httpx.AsyncClient,
    tenant_a: ApiTenant,
    idp: FakeIdentityProvider,
    method: str,
    body: dict[str, Any] | None,
) -> None:
    # An invited (not yet active) admin does not count.
    await _invite(api, tenant_a, "pending@clinic.eu", ["company_admin"])
    calls = len(idp.calls)
    admin = await _user_id(tenant_a, tenant_a.admin_subject)
    response = await api.request(
        method, f"/v1/users/{admin}", headers=tenant_a.headers(), json=body
    )
    assert response.status_code == 422
    assert response.json()["code"] == "last_admin"
    assert len(idp.calls) == calls


async def test_T_P2_34_an_admin_can_be_demoted_while_another_is_active(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    second = await tenant_a.add_user(("company_admin",))
    admin = await _user_id(tenant_a, tenant_a.admin_subject)
    response = await api.patch(
        f"/v1/users/{admin}", headers=tenant_a.headers(sub=second), json={"roles": ["staff"]}
    )
    assert response.status_code == 200, response.text
    again = await api.patch(
        f"/v1/users/{await _user_id(tenant_a, second)}",
        headers=tenant_a.headers(sub=second),
        json={"status": "disabled"},
    )
    assert again.json()["code"] == "last_admin"


# --- T-P2-35 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/v1/users", None),
        ("POST", "/v1/users", {"email": "x@y.eu", "roles": ["staff"]}),
        ("PATCH", "/v1/users/00000000-0000-4000-8000-000000000000", {"roles": ["staff"]}),
        ("DELETE", "/v1/users/00000000-0000-4000-8000-000000000000", None),
        ("GET", "/v1/api-keys", None),
        ("POST", "/v1/api-keys", {"name": "k", "kind": "secret", "scopes": ["booking"]}),
        ("POST", "/v1/api-keys/00000000-0000-4000-8000-000000000000/rotate", {}),
        ("DELETE", "/v1/api-keys/00000000-0000-4000-8000-000000000000", None),
        ("GET", "/v1/security-events", None),
    ],
)
async def test_T_P2_35_api_keys_even_with_admin_need_a_user_token(
    api: httpx.AsyncClient, tenant_a: ApiTenant, method: str, path: str, body: Any
) -> None:
    key = await tenant_a.api_key(("admin", "staff", "booking", "conversation"))
    response = await api.request(method, path, headers=bearer(key), json=body)
    assert response.status_code == 403
    assert response.json()["code"] == "user_token_required"
