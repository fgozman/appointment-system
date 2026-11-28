"""T-D-19: the app refuses to start in `production` with the direct Anthropic provider,
a missing required variable, or a non-HTTPS issuer (DEPLOYMENT.md 6.1)."""

import base64

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from appointments.cli import create_cli
from appointments.config import (
    PRODUCTION_REQUIRED,
    WORKER_PRODUCTION_REQUIRED,
    DatabaseSettings,
    Settings,
    WorkerSettings,
)
from appointments.main import create_app

PRODUCTION = {
    "APP_ENV": "production",
    "DATABASE_URL": "postgresql+asyncpg://app_api@db.internal/appointments",
    "PLATFORM_DATABASE_URL": "postgresql+asyncpg://app_platform@db.internal/appointments",
    "OIDC_PLATFORM_ISSUER": "https://auth.example.eu/realms/platform",
    "OIDC_CUSTOMERS_ISSUER": "https://auth.example.eu/realms/customers",
    "KEYCLOAK_ADMIN_CLIENT_SECRET": "kc-secret-value",
    "WEBHOOK_SECRET_ENCRYPTION_KEY": base64.b64encode(bytes(range(32))).decode(),  # test-only
    "PUBLIC_BASE_URL": "https://api.example.eu",
}


@pytest.fixture
def production_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in (*PRODUCTION, "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in PRODUCTION.items():
        monkeypatch.setenv(name, value)
    return monkeypatch


def test_T_D_19_complete_production_configuration_starts(
    production_env: pytest.MonkeyPatch,
) -> None:
    settings = Settings()
    assert settings.app_env == "production"
    assert settings.blocked_model_providers == frozenset({"anthropic"})


def test_T_D_19_required_variables_are_the_agreed_list() -> None:
    assert set(PRODUCTION_REQUIRED) == set(PRODUCTION) - {"APP_ENV"}


@pytest.mark.parametrize("name", sorted(set(PRODUCTION) - {"APP_ENV"}))
def test_T_D_19_missing_required_variable_refuses_to_start(
    production_env: pytest.MonkeyPatch, name: str
) -> None:
    production_env.delenv(name)
    with pytest.raises(ValidationError, match=f"(?i){name}"):
        Settings()


@pytest.mark.parametrize("name", ["PLATFORM_DATABASE_URL", "KEYCLOAK_ADMIN_CLIENT_SECRET"])
def test_T_D_19_empty_required_variable_refuses_to_start(
    production_env: pytest.MonkeyPatch, name: str
) -> None:
    production_env.setenv(name, " ")
    with pytest.raises(ValidationError, match=name):
        Settings()


@pytest.mark.parametrize("name", ["OIDC_PLATFORM_ISSUER", "OIDC_CUSTOMERS_ISSUER"])
def test_T_D_19_non_https_issuer_refuses_to_start(
    production_env: pytest.MonkeyPatch, name: str
) -> None:
    production_env.setenv(name, "http://auth.example.eu/realms/x")
    with pytest.raises(ValidationError, match=name):
        Settings()


def test_T_D_19_non_https_public_base_url_refuses_to_start(
    production_env: pytest.MonkeyPatch,
) -> None:
    production_env.setenv("PUBLIC_BASE_URL", "http://api.example.eu")
    with pytest.raises(ValidationError, match="PUBLIC_BASE_URL"):
        Settings()


def test_T_D_19_direct_anthropic_credentials_refuse_to_start(
    production_env: pytest.MonkeyPatch,
) -> None:
    production_env.setenv("ANTHROPIC_API_KEY", "sk-ant-not-allowed")
    with pytest.raises(ValidationError, match="ANTHROPIC_API_KEY") as error:
        Settings()
    assert "sk-ant-not-allowed" not in str(error.value)  # values never echoed


def test_T_D_19_error_never_echoes_secret_values(production_env: pytest.MonkeyPatch) -> None:
    production_env.setenv("OIDC_PLATFORM_ISSUER", "http://auth.example.eu/realms/platform")
    production_env.delenv("PLATFORM_DATABASE_URL")
    with pytest.raises(ValidationError) as error:
        Settings()
    assert "kc-secret-value" not in str(error.value)
    assert PRODUCTION["WEBHOOK_SECRET_ENCRYPTION_KEY"] not in str(error.value)
    assert "app_api@" not in str(error.value)


@pytest.mark.parametrize("env", ["local", "ci", "staging"])
def test_T_D_19_other_environments_keep_their_defaults(
    monkeypatch: pytest.MonkeyPatch, env: str
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-dev")  # allowed with test data (SPEC 12.3)
    settings = Settings(app_env=env, database_url="postgresql+asyncpg://x@y/z")
    assert settings.blocked_model_providers == frozenset()


def test_T_D_19_api_refuses_to_start(production_env: pytest.MonkeyPatch) -> None:
    production_env.setenv("OIDC_CUSTOMERS_ISSUER", "http://auth.example.eu/realms/customers")
    with pytest.raises(ValidationError):
        create_app()


def test_T_D_19_worker_refuses_to_start(production_env: pytest.MonkeyPatch) -> None:
    production_env.delenv("WEBHOOK_SECRET_ENCRYPTION_KEY")
    result = CliRunner().invoke(create_cli(), ["worker", "--once"])
    assert result.exit_code != 0
    assert isinstance(result.exception, ValidationError)


def test_T_D_19_migrate_needs_only_the_owner_database_url(
    production_env: pytest.MonkeyPatch,
) -> None:
    # The one-shot migrate service (app_owner) gets no API secrets (DEPLOYMENT.md 6.1, 11).
    for name in PRODUCTION_REQUIRED:
        if name != "DATABASE_URL":
            production_env.delenv(name)
    production_env.setenv("ANTHROPIC_API_KEY", "irrelevant-for-migrations")
    assert DatabaseSettings().database_url == PRODUCTION["DATABASE_URL"]


WORKER_REQUIRED = {"DATABASE_URL", "WEBHOOK_SECRET_ENCRYPTION_KEY", "PUBLIC_BASE_URL"}


def test_T_D_19_worker_needs_only_its_own_variables(production_env: pytest.MonkeyPatch) -> None:
    # Least privilege: the worker never holds the Keycloak admin secret or app_platform URL.
    assert set(WORKER_PRODUCTION_REQUIRED) == WORKER_REQUIRED
    for name in set(PRODUCTION_REQUIRED) - WORKER_REQUIRED:
        production_env.delenv(name)
    assert WorkerSettings().app_env == "production"


@pytest.mark.parametrize("name", sorted(WORKER_REQUIRED))
def test_T_D_19_worker_refuses_to_start_without_its_variables(
    production_env: pytest.MonkeyPatch, name: str
) -> None:
    production_env.delenv(name)
    with pytest.raises(ValidationError, match=f"(?i){name}"):
        WorkerSettings()


def test_T_D_19_worker_refuses_direct_anthropic_credentials(
    production_env: pytest.MonkeyPatch,
) -> None:
    production_env.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    with pytest.raises(ValidationError, match="ANTHROPIC_API_KEY"):
        WorkerSettings()


def test_T_D_19_worker_cli_uses_the_worker_settings(
    production_env: pytest.MonkeyPatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    production_env.delenv("KEYCLOAK_ADMIN_CLIENT_SECRET")
    production_env.delenv("PLATFORM_DATABASE_URL")
    seen: list[object] = []

    async def fake_run(settings: object, once: bool) -> None:
        seen.append(settings)

    monkeypatch.setattr("appointments.worker.process.run", fake_run)
    result = CliRunner().invoke(create_cli(), ["worker", "--once"])
    assert result.exit_code == 0, result.output
    assert isinstance(seen[0], WorkerSettings)
