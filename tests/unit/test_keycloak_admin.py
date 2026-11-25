"""Keycloak admin adapter behind IdentityProviderPort (SPEC 4.3), tested with respx."""

import json
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import respx

from appointments.adapters.keycloak_admin import KeycloakAdmin
from appointments.ports.identity_provider import IdentityProviderError, IdentityProviderPort
from tests.fakes.clock import FakeClock

BASE = "http://keycloak:8080"
ADMIN = f"{BASE}/admin/realms"
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def router() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False, assert_all_mocked=True) as mock:
        for realm in ("platform", "customers"):
            mock.post(f"{BASE}/realms/{realm}/protocol/openid-connect/token").mock(
                return_value=httpx.Response(
                    200, json={"access_token": f"{realm}-token", "expires_in": 300}
                )
            )
        yield mock


@pytest.fixture
async def admin(clock: FakeClock, router: respx.MockRouter) -> AsyncIterator[KeycloakAdmin]:
    async with httpx.AsyncClient() as http:
        yield KeycloakAdmin(
            http,
            base_url=BASE,
            client_id="appointments-admin",
            client_secret="s3cret",
            platform_realm="platform",
            customers_realm="customers",
            clock=clock,
        )


def _created(location: str) -> httpx.Response:
    return httpx.Response(201, headers={"Location": location})


def _roles(router: respx.MockRouter, realm: str) -> None:
    """Roles the service account may map (no `view-realm` needed, Keycloak 26.8+)."""
    available = [
        {"id": f"role-{name}", "name": name, "composite": False}
        for name in ("company_admin", "staff", "platform_admin")
    ]
    router.get(url__regex=rf"{ADMIN}/{realm}/users/[^/]+/role-mappings/realm/available").mock(
        return_value=httpx.Response(200, json=available)
    )


def test_T_P2_29_adapter_implements_the_port(admin: KeycloakAdmin) -> None:
    assert isinstance(admin, IdentityProviderPort)


async def test_T_P2_30_create_organization_returns_the_id_from_location(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    route = router.post(f"{ADMIN}/customers/organizations").mock(
        return_value=_created(f"{ADMIN}/customers/organizations/org-123")
    )
    assert await admin.create_organization("Acme Clinic", "acme-clinic") == "org-123"
    request = route.calls.last.request
    assert request.headers["Authorization"] == "Bearer customers-token"
    assert json.loads(request.content) == {
        "name": "Acme Clinic",
        "alias": "acme-clinic",
        "enabled": True,
    }


async def test_T_P2_30_admin_token_uses_client_credentials_and_is_cached(
    admin: KeycloakAdmin, router: respx.MockRouter, clock: FakeClock
) -> None:
    router.post(f"{ADMIN}/customers/organizations").mock(
        return_value=_created(f"{ADMIN}/customers/organizations/o")
    )
    token_route = router.routes[1]  # customers token endpoint
    await admin.create_organization("A", "a")
    await admin.create_organization("B", "b")
    assert token_route.call_count == 1
    form = dict(httpx.QueryParams(token_route.calls.last.request.content.decode()))
    assert form == {
        "grant_type": "client_credentials",
        "client_id": "appointments-admin",
        "client_secret": "s3cret",
    }
    clock.advance(timedelta(seconds=271))  # refreshed 30 s before expiry
    await admin.create_organization("C", "c")
    assert token_route.call_count == 2


async def test_T_P2_33_invite_user_creates_assigns_roles_joins_org_and_emails(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    _roles(router, "customers")
    create = router.post(f"{ADMIN}/customers/users").mock(
        return_value=_created(f"{ADMIN}/customers/users/u-1")
    )
    roles = router.post(f"{ADMIN}/customers/users/u-1/role-mappings/realm").mock(
        return_value=httpx.Response(204)
    )
    member = router.post(f"{ADMIN}/customers/organizations/org-1/members").mock(
        return_value=httpx.Response(201)
    )
    email = router.put(f"{ADMIN}/customers/users/u-1/execute-actions-email").mock(
        return_value=httpx.Response(204)
    )
    subject = await admin.invite_user("org-1", "ana@clinic.eu", ["staff"])
    assert subject == "u-1"
    assert json.loads(create.calls.last.request.content) == {
        "username": "ana@clinic.eu",
        "email": "ana@clinic.eu",
        "enabled": True,
        "emailVerified": False,
        "requiredActions": ["UPDATE_PASSWORD", "VERIFY_EMAIL"],
    }
    assert json.loads(roles.calls.last.request.content) == [{"id": "role-staff", "name": "staff"}]
    assert json.loads(member.calls.last.request.content) == "u-1"
    assert json.loads(email.calls.last.request.content) == ["UPDATE_PASSWORD", "VERIFY_EMAIL"]


async def test_T_P2_33_invite_existing_user_reuses_them(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    _roles(router, "customers")
    router.post(f"{ADMIN}/customers/users").mock(return_value=httpx.Response(409))
    lookup = router.get(f"{ADMIN}/customers/users").mock(
        return_value=httpx.Response(200, json=[{"id": "u-9", "email": "ana@clinic.eu"}])
    )
    router.post(f"{ADMIN}/customers/users/u-9/role-mappings/realm").mock(
        return_value=httpx.Response(204)
    )
    router.post(f"{ADMIN}/customers/organizations/org-1/members").mock(
        return_value=httpx.Response(201)
    )
    router.put(f"{ADMIN}/customers/users/u-9/execute-actions-email").mock(
        return_value=httpx.Response(204)
    )
    assert await admin.invite_user("org-1", "ana@clinic.eu", ["company_admin"]) == "u-9"
    assert lookup.calls.last.request.url.params["email"] == "ana@clinic.eu"
    assert lookup.calls.last.request.url.params["exact"] == "true"


async def test_T_P2_34_set_roles_adds_missing_and_removes_extra_application_roles(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    _roles(router, "customers")
    mappings = f"{ADMIN}/customers/users/u-1/role-mappings/realm"
    router.get(mappings).mock(
        return_value=httpx.Response(
            200,
            json=[
                {"id": "role-company_admin", "name": "company_admin"},
                {"id": "d", "name": "default-roles-customers"},
            ],
        )
    )
    add = router.post(mappings).mock(return_value=httpx.Response(204))
    remove = router.delete(mappings).mock(return_value=httpx.Response(204))
    await admin.set_roles("u-1", ["staff"])
    assert json.loads(add.calls.last.request.content) == [{"id": "role-staff", "name": "staff"}]
    assert json.loads(remove.calls.last.request.content) == [
        {"id": "role-company_admin", "name": "company_admin"}
    ]


async def test_T_P2_34_disable_enable_and_remove_member(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    update = router.put(f"{ADMIN}/customers/users/u-1").mock(return_value=httpx.Response(204))
    remove = router.delete(f"{ADMIN}/customers/organizations/org-1/members/u-1").mock(
        return_value=httpx.Response(204)
    )
    await admin.disable_user("u-1")
    assert json.loads(update.calls.last.request.content) == {"enabled": False}
    await admin.enable_user("u-1")
    assert json.loads(update.calls.last.request.content) == {"enabled": True}
    await admin.remove_member("org-1", "u-1")
    assert remove.called


async def test_T_P2_29_create_platform_admin_requires_password_and_mfa(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    _roles(router, "platform")
    create = router.post(f"{ADMIN}/platform/users").mock(
        return_value=_created(f"{ADMIN}/platform/users/p-1")
    )
    roles = router.post(f"{ADMIN}/platform/users/p-1/role-mappings/realm").mock(
        return_value=httpx.Response(204)
    )
    email = router.put(f"{ADMIN}/platform/users/p-1/execute-actions-email").mock(
        return_value=httpx.Response(204)
    )
    assert await admin.create_platform_admin("ops@example.eu") == "p-1"
    body = json.loads(create.calls.last.request.content)
    assert body["requiredActions"] == ["UPDATE_PASSWORD", "CONFIGURE_TOTP"]
    assert body["email"] == "ops@example.eu"
    assert json.loads(roles.calls.last.request.content) == [
        {"id": "role-platform_admin", "name": "platform_admin"}
    ]
    assert json.loads(email.calls.last.request.content) == ["UPDATE_PASSWORD", "CONFIGURE_TOTP"]


async def test_T_P2_29_list_platform_admins(admin: KeycloakAdmin, router: respx.MockRouter) -> None:
    """Needs only view-users: list the realm's users, keep those holding platform_admin."""
    users = router.get(f"{ADMIN}/platform/users").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"id": "p-1", "email": "ops@example.eu"},
                {"id": "p-2", "email": "pending@example.eu"},
            ],
        )
    )
    router.get(f"{ADMIN}/platform/users/p-1/role-mappings/realm/composite").mock(
        return_value=httpx.Response(200, json=[{"id": "r", "name": "platform_admin"}])
    )
    router.get(f"{ADMIN}/platform/users/p-2/role-mappings/realm/composite").mock(
        return_value=httpx.Response(200, json=[{"id": "d", "name": "default-roles-platform"}])
    )
    admins = await admin.list_platform_admins()
    assert [(a.id, a.email) for a in admins] == [("p-1", "ops@example.eu")]
    assert users.calls.last.request.url.params["max"] == "1000"


async def test_T_P2_30_errors_raise_identity_provider_error_without_secrets(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    router.post(f"{ADMIN}/customers/organizations").mock(return_value=httpx.Response(500))
    with pytest.raises(IdentityProviderError) as error:
        await admin.create_organization("A", "a")
    assert "s3cret" not in str(error.value)
    router.post(f"{ADMIN}/customers/organizations").mock(side_effect=httpx.ConnectError("down"))
    with pytest.raises(IdentityProviderError):
        await admin.create_organization("A", "a")


async def test_T_P2_30_token_failure_raises_identity_provider_error(
    admin: KeycloakAdmin, router: respx.MockRouter
) -> None:
    router.post(f"{BASE}/realms/customers/protocol/openid-connect/token").mock(
        return_value=httpx.Response(401, json={"error": "unauthorized_client"})
    )
    with pytest.raises(IdentityProviderError):
        await admin.create_organization("A", "a")
