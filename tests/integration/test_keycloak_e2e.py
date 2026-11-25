"""T-P2-43 (slow): a real Keycloak issues a token the API accepts end to end.

The container imports all three realm files, so the production realms are also proven
importable. Only this test talks to a real identity provider.
"""

from collections.abc import Iterator

import httpx
import jwt
import pytest
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.adapters.system_clock import SystemClock
from appointments.config import Settings
from appointments.container import AppOverrides
from appointments.main import create_app
from tests.api.asgi import running
from tests.api.database import SharedConnectionDatabase
from tests.auth.keycloak import keycloak
from tests.deploy.docker import requires_docker
from tests.integration import factories

pytestmark = [pytest.mark.slow, pytest.mark.docker, requires_docker]

UNREACHABLE_DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"


@pytest.fixture(scope="module")
def keycloak_url() -> Iterator[str]:
    with keycloak() as url:
        yield url


def _password_token(base: str) -> str:
    response = httpx.post(
        f"{base}/realms/test/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "test-client",
            "username": "admin@acme-clinic.test",
            "password": "test-only-password",
            "scope": "openid organization",
        },
    )
    assert response.status_code == 200, response.text
    token: str = response.json()["access_token"]
    return token


def test_T_P2_43_production_realms_import_without_direct_grants(keycloak_url: str) -> None:
    for realm in ("platform", "customers"):
        response = httpx.post(
            f"{keycloak_url}/realms/{realm}/protocol/openid-connect/token",
            data={
                "grant_type": "password",
                "client_id": "appointments-cli",
                "username": "x",
                "password": "y",
            },
        )
        assert response.status_code in (400, 401), response.text  # never a token


async def test_T_P2_43_real_keycloak_token_is_accepted_end_to_end(
    keycloak_url: str, db_connection: AsyncConnection
) -> None:
    token = _password_token(keycloak_url)
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["typ"] == "Bearer"
    assert "appointments-api" in (
        claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
    )
    ((alias, membership),) = claims["organization"].items()
    assert alias == "acme-clinic"

    company = await factories.create_company(db_connection, idp_organization_id=membership["id"])
    await factories.create_company_user(
        db_connection, company, ("company_admin",), idp_subject=claims["sub"], status="invited"
    )
    settings = Settings(
        database_url=UNREACHABLE_DB,
        oidc_customers_issuer=f"{keycloak_url}/realms/test",
        oidc_customers_clients="test-client",
    )
    overrides = AppOverrides(
        clock=SystemClock(),  # the real IdP signs with real time
        database=SharedConnectionDatabase(db_connection),
    )
    async with running(create_app(settings, overrides=overrides)) as api:
        response = await api.get("/v1/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200, response.text
    me = response.json()
    assert me["type"] == "company_user"
    assert me["company_id"] == str(company)
    assert me["roles"] == ["company_admin"]
    assert me["scopes"] == ["admin", "booking", "conversation", "staff"]


async def test_T_P2_43_keycloak_admin_adapter_against_real_keycloak(keycloak_url: str) -> None:
    """The service account's least-privilege roles suffice for the adapter's calls.

    Invitation emails need SMTP, which the container lacks; they are covered with respx."""
    from appointments.adapters.keycloak_admin import KeycloakAdmin

    async with httpx.AsyncClient() as http:
        admin = KeycloakAdmin(
            http,
            base_url=keycloak_url,
            client_id="appointments-admin",
            client_secret="test-only-admin-secret",
            platform_realm="test",
            customers_realm="test",
            clock=SystemClock(),
        )
        org_id = await admin.create_organization("Beta Desk", "beta-desk")
        assert org_id

        token = _password_token(keycloak_url)
        user_id = jwt.decode(token, options={"verify_signature": False})["sub"]
        await admin.set_roles(user_id, ["company_admin", "staff"])
        await admin.set_roles(user_id, ["company_admin"])
        await admin.disable_user(user_id)
        await admin.enable_user(user_id)
        assert await admin.list_platform_admins() == []
