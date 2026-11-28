"""T-D-19 (decision 1a): in `production` the model registry refuses the direct Anthropic API
(SPEC 12.3: real client data only through an EU route)."""

from collections.abc import AsyncIterator

import httpx
import pytest

from appointments.config import Settings
from appointments.container import AppOverrides
from tests.api.conftest import UNREACHABLE_DB, ApiTenant, _api
from tests.auth.tokens import JwksServer

PATH = "/v1/model-registry/understand_message"


@pytest.fixture
def production_settings(auth_settings: Settings) -> Settings:
    given = auth_settings.model_dump(include=set(auth_settings.model_fields_set))
    return Settings(
        **given
        | {
            "app_env": "production",
            "platform_database_url": UNREACHABLE_DB,
            "keycloak_admin_client_secret": "test-secret",
        }
    )


@pytest.fixture
async def production_api(
    production_settings: Settings, app_overrides: AppOverrides, jwks: JwksServer
) -> AsyncIterator[httpx.AsyncClient]:
    async with _api(production_settings, app_overrides) as client:
        yield client


async def test_T_D_19_registry_refuses_anthropic_in_production(
    production_api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    response = await production_api.put(
        PATH, headers=tenant_a.headers(), json={"provider": "anthropic", "model": "claude-x"}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "invalid_request"
    assert body["errors"][0]["loc"] == ["body", "provider"]


async def test_T_D_19_registry_accepts_an_eu_route_in_production(
    production_api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    response = await production_api.put(
        PATH, headers=tenant_a.headers(), json={"provider": "bedrock", "model": "eu.claude-x"}
    )
    assert response.status_code == 200, response.text


async def test_T_D_19_registry_allows_anthropic_outside_production(
    api: httpx.AsyncClient, tenant_a: ApiTenant
) -> None:
    response = await api.put(
        PATH, headers=tenant_a.headers(), json={"provider": "anthropic", "model": "claude-x"}
    )
    assert response.status_code == 200, response.text
