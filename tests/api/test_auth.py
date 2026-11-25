"""Authentication, principals and scopes through the API (SPEC 10.4, BR-22)."""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import text

from tests.api.conftest import NOW, ApiTenant, bearer
from tests.auth.tokens import SigningKey, TokenFactory, organization
from tests.fakes.clock import FakeClock

PROBLEM = "application/problem+json"
ADMIN_ROUTE = ("PATCH", "/v1/company", {"slots_shown": 6})
STAFF_ROUTE = ("GET", "/v1/resources", None)


def _problem(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"].startswith(PROBLEM)
    assert response.json()["code"] == code


async def _call(
    api: httpx.AsyncClient, route: tuple[str, str, object], headers: dict[str, str]
) -> httpx.Response:
    method, path, body = route
    return await api.request(method, path, headers=headers, json=body)


# --- T-P2-01: missing or invalid credentials -----------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="missing"),
        pytest.param({"Authorization": "Basic dXNlcjpwYXNz"}, id="basic-scheme"),
        pytest.param({"Authorization": "Bearer"}, id="empty-bearer"),
        pytest.param({"Authorization": "Bearer not-a-jwt"}, id="malformed-jwt"),
        pytest.param({"Authorization": "Bearer apk_live_short"}, id="malformed-key"),
    ],
)
async def test_T_P2_01_missing_or_malformed_credential_is_unauthorized(
    api: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    response = await api.get("/v1/me", headers=headers)
    _problem(response, 401, "unauthorized")
    assert response.headers["www-authenticate"].startswith("Bearer")


async def test_T_P2_01_token_signed_by_an_unknown_key_is_unauthorized(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tokens: TokenFactory
) -> None:
    token = tokens.make_token(
        organization=organization(tenant_a.org_id), key=SigningKey.rsa("test-key")
    )
    _problem(await api.get("/v1/me", headers=bearer(token)), 401, "unauthorized")


async def test_T_P2_01_revoked_api_key_is_unauthorized(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = await tenant_a.api_key(revoked_at=NOW - timedelta(minutes=1))
    _problem(await api.get("/v1/me", headers=bearer(key)), 401, "unauthorized")


async def test_T_P2_01_unknown_or_tampered_api_key_is_unauthorized(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    from appointments.domain.api_keys import generate_api_key
    from tests.fakes.random import FakeRandomSource

    unknown = generate_api_key(FakeRandomSource(seed=99), "secret").key
    _problem(await api.get("/v1/me", headers=bearer(unknown)), 401, "unauthorized")

    key = await tenant_a.api_key()
    # Same key id, different secret with a valid checksum: the hash does not match.
    impostor = generate_api_key(FakeRandomSource(seed=98), "secret").key
    key_id = key.split("_")[2]
    from appointments.domain.api_keys import _checksum  # test-only access to rebuild a key

    forged_body = f"apk_live_{key_id}_{impostor.split('_')[3][:30]}"
    forged = forged_body + _checksum(forged_body)
    _problem(await api.get("/v1/me", headers=bearer(forged)), 401, "unauthorized")


async def test_T_P2_01_malformed_key_is_rejected_without_a_database_query(
    api: httpx.AsyncClient, database: object
) -> None:
    before = database.transactions  # type: ignore[attr-defined]
    response = await api.get("/v1/me", headers=bearer("apk_live_AAAAAAAAAAAA_" + "B" * 36))
    _problem(response, 401, "unauthorized")
    assert database.transactions == before  # type: ignore[attr-defined]


# --- T-P2-02: scope checks ------------------------------------------------------------------


async def test_T_P2_02_key_without_the_routes_scope_is_forbidden(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = await tenant_a.api_key(("booking",))
    _problem(await _call(api, STAFF_ROUTE, bearer(key)), 403, "insufficient_scope")
    _problem(await _call(api, ADMIN_ROUTE, bearer(key)), 403, "insufficient_scope")


async def test_T_P2_02_key_with_the_routes_scope_is_allowed(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = await tenant_a.api_key(("staff",))
    assert (await _call(api, STAFF_ROUTE, bearer(key))).status_code == 200


# --- T-P2-18 / T-P2-42: principals and /v1/me ----------------------------------------------


async def test_T_P2_18_company_admin_token_maps_to_company_principal(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    response = await api.get("/v1/me", headers=tenant_a.headers())
    assert response.status_code == 200, response.text
    me = response.json()
    assert me["type"] == "company_user"
    assert me["subject"] == tenant_a.admin_subject
    assert me["company_id"] == str(tenant_a.company_id)
    assert me["roles"] == ["company_admin"]
    assert me["scopes"] == ["admin", "booking", "conversation", "staff"]


async def test_T_P2_42_me_for_user_token_includes_expiry(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    token = tenant_a.token(exp=NOW + timedelta(minutes=4))
    me = (await api.get("/v1/me", headers=bearer(token))).json()
    assert me["expires_at"] == "2026-03-02T09:04:00Z"


async def test_T_P2_42_me_for_api_key(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    key = await tenant_a.api_key(("booking", "conversation"), expires_at=NOW + timedelta(days=30))
    response = await api.get("/v1/me", headers=bearer(key))
    assert response.status_code == 200, response.text
    assert response.json() == {
        "type": "api_key",
        "subject": key.split("_")[2],
        "company_id": str(tenant_a.company_id),
        "roles": [],
        "scopes": ["booking", "conversation"],
        "expires_at": "2026-04-01T09:00:00Z",
    }


async def test_T_P2_42_me_for_platform_admin(api: httpx.AsyncClient, tokens: TokenFactory) -> None:
    token = tokens.make_token("platform", ("platform_admin",), sub="ops-1")
    me = (await api.get("/v1/me", headers=bearer(token))).json()
    assert me["type"] == "platform_admin"
    assert me["subject"] == "ops-1"
    assert me["company_id"] is None
    assert me["roles"] == ["platform_admin"]
    assert me["scopes"] == ["platform"]


# --- T-P2-19: expiry code through the API ---------------------------------------------------


async def test_T_P2_19_expired_token_is_token_expired(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    token = tenant_a.token(exp=NOW - timedelta(seconds=61))
    _problem(await api.get("/v1/me", headers=bearer(token)), 401, "token_expired")


async def test_T_P2_38_expired_api_key_is_key_expired(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = await tenant_a.api_key(expires_at=NOW)
    _problem(await api.get("/v1/me", headers=bearer(key)), 401, "key_expired")


# --- T-P2-24: organization claim -------------------------------------------------------------


@pytest.mark.parametrize(
    "claim",
    [
        pytest.param(None, id="no-organization"),
        pytest.param({}, id="empty-map"),
        pytest.param(["acme"], id="aliases-without-ids"),
        pytest.param({"acme": {}}, id="entry-without-id"),
        pytest.param("acme", id="string"),
    ],
)
async def test_T_P2_24_missing_or_unusable_organization_is_no_company(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tokens: TokenFactory, claim: object
) -> None:
    kwargs = {} if claim is None else {"organization": claim}
    token = tokens.make_token(sub=tenant_a.admin_subject, **kwargs)  # type: ignore[arg-type]
    _problem(await api.get("/v1/me", headers=bearer(token)), 403, "no_company")


async def test_T_P2_24_several_organizations_is_no_company(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant, tokens: TokenFactory
) -> None:
    claim = {"a": {"id": tenant_a.org_id}, "b": {"id": tenant_b.org_id}}
    token = tokens.make_token(organization=claim, sub=tenant_a.admin_subject)
    _problem(await api.get("/v1/me", headers=bearer(token)), 403, "no_company")


async def test_T_P2_24_unknown_organization_is_no_company(
    api: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    token = tokens.make_token(organization=organization("org-nobody-knows"))
    _problem(await api.get("/v1/me", headers=bearer(token)), 403, "no_company")


async def test_T_P2_24_user_unknown_to_the_company_is_unauthorized(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    # A user of company B presenting company A's organization (or an unknown subject).
    token = tenant_a.token(sub=tenant_b.admin_subject)
    _problem(await api.get("/v1/me", headers=bearer(token)), 401, "unauthorized")


# --- T-P2-25: platform principals have only `platform` ---------------------------------------


@pytest.mark.parametrize(
    "route", [ADMIN_ROUTE, STAFF_ROUTE, ("GET", "/v1/service-categories", None)]
)
async def test_T_P2_25_platform_token_cannot_reach_tenant_endpoints(
    api: httpx.AsyncClient, tokens: TokenFactory, route: tuple[str, str, object]
) -> None:
    token = tokens.make_token("platform", ("platform_admin",))
    _problem(await _call(api, route, bearer(token)), 403, "insufficient_scope")


async def test_T_P2_25_tenant_roles_in_a_platform_token_grant_nothing(
    api: httpx.AsyncClient, tokens: TokenFactory
) -> None:
    token = tokens.make_token("platform", ("company_admin", "staff"))
    me = (await api.get("/v1/me", headers=bearer(token))).json()
    assert me["scopes"] == []
    assert me["roles"] == []


async def test_T_P2_25_app_platform_cannot_select_appointments(db_connection: object) -> None:
    from sqlalchemy.exc import DBAPIError
    from sqlalchemy.ext.asyncio import AsyncConnection

    assert isinstance(db_connection, AsyncConnection)
    await db_connection.execute(text("SET LOCAL ROLE app_platform"))
    with pytest.raises(DBAPIError) as error:
        async with db_connection.begin_nested():
            await db_connection.execute(text("SELECT count(*) FROM appointments"))
    assert "permission denied" in str(error.value)


# --- T-P2-26: staff tokens ------------------------------------------------------------------


async def test_T_P2_26_staff_token_uses_staff_endpoints_but_not_admin(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    subject = await tenant_a.add_user(("staff",))
    headers = tenant_a.headers(("staff",), sub=subject)
    me = (await api.get("/v1/me", headers=headers)).json()
    assert me["scopes"] == ["staff"]
    assert (await _call(api, STAFF_ROUTE, headers)).status_code == 200
    _problem(await _call(api, ADMIN_ROUTE, headers), 403, "insufficient_scope")


# --- T-P2-27: suspended company -------------------------------------------------------------


async def _set_status(conn: object, company_id: object, suspended: bool) -> None:
    from sqlalchemy.ext.asyncio import AsyncConnection

    assert isinstance(conn, AsyncConnection)
    await conn.execute(
        text(
            "UPDATE companies SET status = :s, suspended_at = CASE WHEN :susp THEN now() END "
            "WHERE id = :c"
        ),
        {"s": "suspended" if suspended else "active", "susp": suspended, "c": company_id},
    )


async def test_T_P2_27_suspended_company_tokens_refused_within_60s_and_restored(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock
) -> None:
    assert (await api.get("/v1/me", headers=tenant_a.headers())).status_code == 200
    await _set_status(tenant_a.conn, tenant_a.company_id, suspended=True)

    clock.advance(timedelta(seconds=60))
    _problem(await api.get("/v1/me", headers=tenant_a.headers()), 403, "company_suspended")

    await _set_status(tenant_a.conn, tenant_a.company_id, suspended=False)
    clock.advance(timedelta(seconds=60))
    assert (await api.get("/v1/me", headers=tenant_a.headers())).status_code == 200


async def test_T_P2_27_suspended_company_keys_refused_at_once(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = await tenant_a.api_key()
    assert (await api.get("/v1/me", headers=bearer(key))).status_code == 200
    await _set_status(tenant_a.conn, tenant_a.company_id, suspended=True)
    _problem(await api.get("/v1/me", headers=bearer(key)), 403, "company_suspended")
    await _set_status(tenant_a.conn, tenant_a.company_id, suspended=False)
    assert (await api.get("/v1/me", headers=bearer(key))).status_code == 200


async def test_T_P2_27_first_token_of_suspended_company_is_refused(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    await _set_status(tenant_a.conn, tenant_a.company_id, suspended=True)
    _problem(await api.get("/v1/me", headers=tenant_a.headers()), 403, "company_suspended")


# --- T-P2-28: disabled company user ---------------------------------------------------------


async def test_T_P2_28_disabled_user_refused_within_60s(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock
) -> None:
    subject = await tenant_a.add_user(("staff",))
    headers = tenant_a.headers(("staff",), sub=subject)
    assert (await api.get("/v1/me", headers=headers)).status_code == 200
    await tenant_a.conn.execute(
        text("UPDATE company_users SET status = 'disabled' WHERE idp_subject = :s"),
        {"s": subject},
    )
    clock.advance(timedelta(seconds=60))
    _problem(await api.get("/v1/me", headers=headers), 401, "unauthorized")


async def test_T_P2_33_first_valid_token_marks_invited_user_active(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    subject = await tenant_a.add_user(("staff",), status="invited")
    assert (
        await api.get("/v1/me", headers=tenant_a.headers(("staff",), sub=subject))
    ).status_code == 200
    row = (
        await tenant_a.conn.execute(
            text("SELECT status, last_seen_at FROM company_users WHERE idp_subject = :s"),
            {"s": subject},
        )
    ).one()
    assert (row.status, row.last_seen_at) == ("active", NOW)
