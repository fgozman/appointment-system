"""T-P2-29: `appointments bootstrap-platform-admin` (SPEC Flow E 1, BR-19)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from typer.testing import CliRunner

from appointments.cli import create_cli, open_keycloak_admin
from appointments.config import IdentityProviderSettings
from appointments.ports.identity_provider import IdentityProviderPort
from tests.fakes.identity_provider import FakeIdentityProvider

runner = CliRunner()


@pytest.fixture
def idp() -> FakeIdentityProvider:
    return FakeIdentityProvider()


def _cli(idp: FakeIdentityProvider):  # type: ignore[no-untyped-def]
    @asynccontextmanager
    async def open_idp() -> AsyncIterator[IdentityProviderPort]:
        yield idp

    return create_cli(open_idp)


def test_T_P2_29_first_run_creates_platform_admin_with_password_and_mfa_actions(
    idp: FakeIdentityProvider,
) -> None:
    result = runner.invoke(_cli(idp), ["bootstrap-platform-admin", "--email", "ops@example.eu"])
    assert result.exit_code == 0, result.output
    admin = idp.by_email("ops@example.eu")
    assert admin.realm == "platform"
    assert admin.roles == {"platform_admin"}
    assert admin.required_actions == ("UPDATE_PASSWORD", "CONFIGURE_TOTP")
    assert "ops@example.eu" not in result.output  # personal data stays out of output/logs


def test_T_P2_29_second_run_is_a_no_op(idp: FakeIdentityProvider) -> None:
    cli = _cli(idp)
    runner.invoke(cli, ["bootstrap-platform-admin", "--email", "ops@example.eu"])
    result = runner.invoke(cli, ["bootstrap-platform-admin", "--email", "other@example.eu"])
    assert result.exit_code == 0
    assert "already exists" in result.output
    assert idp.call_names().count("create_platform_admin") == 1


def test_T_P2_29_additional_adds_another_admin(idp: FakeIdentityProvider) -> None:
    cli = _cli(idp)
    runner.invoke(cli, ["bootstrap-platform-admin", "--email", "ops@example.eu"])
    result = runner.invoke(
        cli, ["bootstrap-platform-admin", "--email", "ops2@example.eu", "--additional"]
    )
    assert result.exit_code == 0, result.output
    assert idp.call_names().count("create_platform_admin") == 2
    assert idp.by_email("ops2@example.eu").roles == {"platform_admin"}


def test_T_P2_29_additional_refuses_an_existing_admin_email(idp: FakeIdentityProvider) -> None:
    cli = _cli(idp)
    runner.invoke(cli, ["bootstrap-platform-admin", "--email", "ops@example.eu"])
    result = runner.invoke(
        cli, ["bootstrap-platform-admin", "--email", "ops@example.eu", "--additional"]
    )
    assert result.exit_code == 0
    assert "already exists" in result.output
    assert idp.call_names().count("create_platform_admin") == 1


def test_T_P2_29_invalid_email_is_a_usage_error(idp: FakeIdentityProvider) -> None:
    result = runner.invoke(_cli(idp), ["bootstrap-platform-admin", "--email", "nope"])
    assert result.exit_code == 2
    assert idp.calls == []


def test_T_P2_29_identity_provider_failure_exits_1(idp: FakeIdentityProvider) -> None:
    idp.fail = True
    result = runner.invoke(_cli(idp), ["bootstrap-platform-admin", "--email", "ops@example.eu"])
    assert result.exit_code == 1
    assert "identity provider" in result.output


async def test_T_P2_29_default_cli_talks_to_keycloak_from_settings() -> None:
    from appointments.adapters.keycloak_admin import KeycloakAdmin

    settings = IdentityProviderSettings(
        keycloak_admin_url="http://kc:8080",
        keycloak_admin_client_secret="x",
        oidc_platform_issuer="http://kc:8080/realms/ops",
        oidc_customers_issuer="http://kc:8080/realms/clients",
    )
    async with open_keycloak_admin(settings) as admin:
        assert isinstance(admin, KeycloakAdmin)
        assert admin._platform == "ops"  # realm names come from the issuers
        assert admin._customers == "clients"
