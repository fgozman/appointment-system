"""T-D-19 (decision 1a): in `production` the model registry refuses the direct Anthropic API
(SPEC 12.3: real client data only through an EU route)."""

from collections.abc import AsyncIterator

import httpx
import pytest
from pydantic import ValidationError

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


# A developer's or a deployment's real provider credentials (values are fakes): the EU routes
# may be configured in production; the direct Anthropic API never.
EU_ROUTE_CREDENTIALS = {
    "openai_compatible": {"OPENAI_API_KEY": "sk-openai-real-looking"},
    "bedrock": {
        "AWS_ACCESS_KEY_ID": "AKIAREALLOOKING",
        "AWS_SECRET_ACCESS_KEY": "aws-secret-real-looking",
        "AWS_REGION": "eu-central-1",
    },
    "vertex": {"GOOGLE_CLOUD_PROJECT": "real-project", "GOOGLE_CLOUD_LOCATION": "europe-west4"},
}


@pytest.mark.parametrize("route", sorted(EU_ROUTE_CREDENTIALS))
async def test_T_D_19_production_with_eu_route_credentials_still_refuses_anthropic(
    monkeypatch: pytest.MonkeyPatch,
    production_settings: Settings,
    app_overrides: AppOverrides,
    jwks: JwksServer,
    tenant_a: ApiTenant,
    route: str,
) -> None:
    for name, value in EU_ROUTE_CREDENTIALS[route].items():
        monkeypatch.setenv(name, value)
    async with _api(production_settings, app_overrides) as api:
        refused = await api.put(
            PATH, headers=tenant_a.headers(), json={"provider": "anthropic", "model": "claude-x"}
        )
        accepted = await api.put(
            PATH, headers=tenant_a.headers(), json={"provider": "bedrock", "model": "eu.claude-x"}
        )
    assert refused.status_code == 422
    assert accepted.status_code == 200, accepted.text


def test_T_D_19_production_api_with_an_anthropic_key_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, auth_settings: Settings
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-real-looking")
    given = auth_settings.model_dump(include=set(auth_settings.model_fields_set))
    with pytest.raises(ValidationError, match="ANTHROPIC_API_KEY") as error:
        Settings(**given | {"app_env": "production", "keycloak_admin_client_secret": "s"})
    assert "sk-ant-real-looking" not in str(error.value)
