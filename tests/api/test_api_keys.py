"""API keys (SPEC 10.2, 10.4, BR-23): T-P2-04, T-P2-36 ... T-P2-39."""

import hashlib
import re
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from tests.api.conftest import NOW, ApiTenant, bearer, security_events
from tests.fakes.clock import FakeClock

KEY_FORMAT = re.compile(r"^apk_(live|pub)_[0-9A-Za-z]{12}_[0-9A-Za-z]{36}$")


async def _create(api: httpx.AsyncClient, tenant: ApiTenant, **body: Any) -> httpx.Response:
    payload = {"name": "Front desk", "kind": "secret", "scopes": ["booking"], **body}
    return await api.post("/v1/api-keys", headers=tenant.headers(), json=payload)


# --- T-P2-04 / T-P2-37 --------------------------------------------------------------------


async def test_T_P2_04_secret_shown_once_listing_never_contains_it_only_hash_stored(
    api: httpx.AsyncClient, tenant_a: ApiTenant, db_connection: Any
) -> None:
    response = await _create(api, tenant_a)
    assert response.status_code == 201, response.text
    created = response.json()
    key = created["key"]
    assert KEY_FORMAT.match(key)
    assert created["key_id"] == key.split("_")[2]

    listing = await api.get("/v1/api-keys", headers=tenant_a.headers())
    assert key not in listing.text
    (item,) = listing.json()["items"]
    assert "key" not in item
    assert "key_hash" not in item
    assert item["id"] == created["id"]

    row = (
        await db_connection.execute(
            text("SELECT * FROM api_keys WHERE id = :i"), {"i": created["id"]}
        )
    ).one()
    assert bytes(row.key_hash) == hashlib.sha256(key.encode()).digest()
    assert key not in str(tuple(row))  # nothing else holds the clear key


async def test_T_P2_37_created_key_authenticates(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    key = (await _create(api, tenant_a, scopes=["staff"])).json()["key"]
    assert (await api.get("/v1/resources", headers=bearer(key))).status_code == 200


async def test_T_P2_37_last_used_at_updated_at_most_once_a_minute(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock, db_connection: Any
) -> None:
    created = (await _create(api, tenant_a)).json()

    async def last_used() -> Any:
        return await db_connection.scalar(
            text("SELECT last_used_at FROM api_keys WHERE id = :i"), {"i": created["id"]}
        )

    assert await last_used() is None
    await api.get("/v1/me", headers=bearer(created["key"]))
    assert await last_used() == NOW
    clock.advance(timedelta(seconds=59))
    await api.get("/v1/me", headers=bearer(created["key"]))
    assert await last_used() == NOW
    clock.advance(timedelta(seconds=1))
    await api.get("/v1/me", headers=bearer(created["key"]))
    assert await last_used() == NOW + timedelta(minutes=1)


async def test_T_P2_37_key_creation_writes_a_security_event_without_the_secret(
    api: httpx.AsyncClient, tenant_a: ApiTenant, db_connection: Any
) -> None:
    created = (await _create(api, tenant_a)).json()
    (event,) = await security_events(db_connection, "api_key_created")
    assert event.detail["api_key_id"] == created["id"]
    assert created["key"] not in str(event.detail)


# --- T-P2-36 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"scopes": ["platform"]}, id="platform-scope"),
        pytest.param({"scopes": []}, id="no-scopes"),
        pytest.param({"scopes": ["booking", "booking"]}, id="duplicate"),
        pytest.param(
            {"kind": "publishable", "scopes": ["booking"], "allowed_origins": ["https://a.eu"]},
            id="publishable-booking",
        ),
        pytest.param(
            {
                "kind": "publishable",
                "scopes": ["conversation", "staff"],
                "allowed_origins": ["https://a.eu"],
            },
            id="publishable-more",
        ),
        pytest.param(
            {"kind": "publishable", "scopes": ["conversation"]}, id="publishable-no-origin"
        ),
        pytest.param(
            {"kind": "publishable", "scopes": ["conversation"], "allowed_origins": ["a.eu"]},
            id="origin-malformed",
        ),
        pytest.param(
            {
                "kind": "publishable",
                "scopes": ["conversation"],
                "allowed_origins": ["https://a.eu/path"],
            },
            id="origin-with-path",
        ),
        pytest.param({"allowed_origins": ["https://a.eu"]}, id="origins-on-secret-key"),
        pytest.param({"kind": "other"}, id="kind"),
        pytest.param({"name": ""}, id="name"),
    ],
)
async def test_T_P2_36_invalid_key_scopes_or_kind_are_422(
    api: httpx.AsyncClient, tenant_a: ApiTenant, body: dict[str, Any]
) -> None:
    response = await _create(api, tenant_a, **body)
    assert response.status_code == 422, response.text
    assert response.json()["code"] == "invalid_request"


async def test_T_P2_36_scopes_must_be_within_the_creators_scopes(
    api: httpx.AsyncClient, tenant_a: ApiTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Today company_admin carries every company scope; simulate a narrower admin.
    from appointments.auth import principal

    narrow = {**principal.ROLE_SCOPES["customers"], "company_admin": frozenset({"admin"})}
    monkeypatch.setitem(principal.ROLE_SCOPES, "customers", narrow)
    response = await _create(api, tenant_a, scopes=["admin", "booking"])
    assert response.status_code == 422
    assert "scope" in response.json()["detail"]


async def test_T_P2_36_valid_publishable_key(api: httpx.AsyncClient, tenant_a: ApiTenant) -> None:
    response = await _create(
        api,
        tenant_a,
        kind="publishable",
        scopes=["conversation"],
        allowed_origins=["https://widget.clinic.eu", "http://localhost:3000"],
    )
    assert response.status_code == 201, response.text
    assert response.json()["key"].startswith("apk_pub_")


# --- T-P2-38 ------------------------------------------------------------------------------


async def test_T_P2_38_expiry_defaults_to_365_days(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    created = (await _create(api, tenant_a)).json()
    assert created["expires_at"] == (NOW + timedelta(days=365)).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize(
    ("delta", "status"),
    [
        (timedelta(days=730), 201),
        (timedelta(days=730, seconds=1), 422),
        (timedelta(seconds=0), 422),
        (timedelta(days=-1), 422),
    ],
)
async def test_T_P2_38_expiry_at_most_730_days_and_in_the_future(
    api: httpx.AsyncClient, tenant_a: ApiTenant, delta: timedelta, status: int
) -> None:
    response = await _create(api, tenant_a, expires_at=(NOW + delta).isoformat())
    assert response.status_code == status, response.text


async def test_T_P2_38_key_expires(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock
) -> None:
    key = (await _create(api, tenant_a, expires_at=(NOW + timedelta(days=1)).isoformat())).json()[
        "key"
    ]
    assert (await api.get("/v1/me", headers=bearer(key))).status_code == 200
    clock.advance(timedelta(days=1))
    response = await api.get("/v1/me", headers=bearer(key))
    assert response.status_code == 401
    assert response.json()["code"] == "key_expired"


# --- T-P2-39 ------------------------------------------------------------------------------


async def test_T_P2_39_rotation_keeps_the_old_key_for_the_grace_period(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock, db_connection: Any
) -> None:
    old = (await _create(api, tenant_a, scopes=["booking", "conversation"])).json()
    rotated = await api.post(
        f"/v1/api-keys/{old['id']}/rotate", headers=tenant_a.headers(), json={}
    )
    assert rotated.status_code == 201, rotated.text
    new = rotated.json()
    assert new["key"] != old["key"]
    assert new["rotated_from_id"] == old["id"]
    assert new["scopes"] == ["booking", "conversation"]
    assert new["name"] == old["name"]

    clock.advance(timedelta(hours=23, minutes=59))
    assert (await api.get("/v1/me", headers=bearer(old["key"]))).status_code == 200
    assert (await api.get("/v1/me", headers=bearer(new["key"]))).status_code == 200
    clock.advance(timedelta(minutes=1))
    assert (await api.get("/v1/me", headers=bearer(old["key"]))).status_code == 401
    assert (await api.get("/v1/me", headers=bearer(new["key"]))).status_code == 200
    assert len(await security_events(db_connection, "api_key_rotated")) == 1


async def test_T_P2_39_custom_grace_hours(
    api: httpx.AsyncClient, tenant_a: ApiTenant, clock: FakeClock
) -> None:
    old = (await _create(api, tenant_a)).json()
    await api.post(
        f"/v1/api-keys/{old['id']}/rotate", headers=tenant_a.headers(), json={"grace_hours": 0}
    )
    assert (await api.get("/v1/me", headers=bearer(old["key"]))).status_code == 401


async def test_T_P2_39_revoked_key_cannot_be_rotated_and_revoke_is_immediate(
    api: httpx.AsyncClient, tenant_a: ApiTenant, db_connection: Any
) -> None:
    old = (await _create(api, tenant_a)).json()
    revoked = await api.delete(f"/v1/api-keys/{old['id']}", headers=tenant_a.headers())
    assert revoked.status_code == 204
    response = await api.get("/v1/me", headers=bearer(old["key"]))
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
    again = await api.delete(f"/v1/api-keys/{old['id']}", headers=tenant_a.headers())
    assert again.status_code == 204  # idempotent, no second event
    rotate = await api.post(f"/v1/api-keys/{old['id']}/rotate", headers=tenant_a.headers(), json={})
    assert rotate.status_code == 409
    assert rotate.json()["code"] == "invalid_transition"
    assert len(await security_events(db_connection, "api_key_revoked")) == 1


async def test_T_P2_39_other_companies_keys_are_404(
    api: httpx.AsyncClient, tenant_a: ApiTenant, tenant_b: ApiTenant
) -> None:
    key_of_b = (await _create(api, tenant_b)).json()
    for method, path in (("DELETE", ""), ("POST", "/rotate")):
        response = await api.request(
            method, f"/v1/api-keys/{key_of_b['id']}{path}", headers=tenant_a.headers(), json={}
        )
        assert response.status_code == 404
