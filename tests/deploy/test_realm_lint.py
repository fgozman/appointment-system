"""T-P2-44: lint of the production realm exports (SPEC 10.4, BR-21), as in git and as the
deploy renders them for production (scripts/render_config.py realms, Phase 10)."""

import json
from pathlib import Path
from typing import Any

import pytest

from scripts import render_config

KEYCLOAK_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keycloak"
PRODUCTION_REALMS = {
    "platform-realm.json": "platform",
    "customers-realm.json": "customers",
}
AUDIENCE = "appointments-api"


def _realm(file: str, directory: Path = KEYCLOAK_DIR) -> dict[str, Any]:
    realm: dict[str, Any] = json.loads((directory / file).read_text())
    return realm


@pytest.fixture(scope="module")
def rendered_production(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("realms")
    render_config.render_realms("production", "appointments.example.eu", out)
    return out


def _scopes(realm: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {scope["name"]: scope for scope in realm.get("clientScopes", [])}


def _mappers(owner: dict[str, Any], mapper_type: str) -> list[dict[str, Any]]:
    return [m for m in owner.get("protocolMappers", []) if m["protocolMapper"] == mapper_type]


def _people_clients(realm: dict[str, Any]) -> list[dict[str, Any]]:
    return [c for c in realm["clients"] if not c.get("serviceAccountsEnabled")]


@pytest.fixture(
    params=[(source, file) for source in ("git", "rendered") for file in sorted(PRODUCTION_REALMS)],
    ids=lambda p: f"{p[0]}-{p[1]}",
)
def realm(request: pytest.FixtureRequest, rendered_production: Path) -> dict[str, Any]:
    source, file = request.param
    realm = _realm(file, KEYCLOAK_DIR if source == "git" else rendered_production)
    assert realm["realm"] == PRODUCTION_REALMS[file]
    return realm


def test_T_P2_44_no_implicit_or_direct_access_grants(realm: dict[str, Any]) -> None:
    assert realm["clients"]
    for client in realm["clients"]:
        assert client.get("implicitFlowEnabled") is False, client["clientId"]
        assert client.get("directAccessGrantsEnabled") is False, client["clientId"]


def test_T_P2_44_public_clients_require_pkce_s256(realm: dict[str, Any]) -> None:
    public = [c for c in realm["clients"] if c.get("publicClient")]
    assert public
    for client in public:
        assert client["attributes"]["pkce.code.challenge.method"] == "S256", client["clientId"]


def test_T_P2_44_redirect_uris_have_no_wildcards(realm: dict[str, Any]) -> None:
    for client in realm["clients"]:
        for uri in client.get("redirectUris", []):
            assert "*" not in uri, (client["clientId"], uri)


def test_T_P2_44_token_lifetimes_and_refresh_rotation(realm: dict[str, Any]) -> None:
    assert 0 < realm["accessTokenLifespan"] <= 300
    assert realm["revokeRefreshToken"] is True
    assert realm["refreshTokenMaxReuse"] == 0
    assert realm["ssoSessionIdleTimeout"] == 30 * 60
    assert realm["ssoSessionMaxLifespan"] == 10 * 60 * 60


def test_T_P2_44_offline_tokens_unavailable(realm: dict[str, Any]) -> None:
    assert "offline_access" not in _scopes(realm)
    roles = {r["name"] for r in realm.get("roles", {}).get("realm", [])}
    assert "offline_access" not in roles
    for client in realm["clients"]:
        assert "offline_access" not in client.get("optionalClientScopes", [])


def test_T_P2_44_self_registration_off_and_brute_force_on(realm: dict[str, Any]) -> None:
    assert realm["registrationAllowed"] is False
    assert realm["bruteForceProtected"] is True


def test_T_P2_44_audience_mapper_on_every_people_client(realm: dict[str, Any]) -> None:
    scopes = _scopes(realm)
    for client in _people_clients(realm):
        owners = [client, *(scopes[name] for name in client["defaultClientScopes"])]
        audiences = [
            m["config"]
            for owner in owners
            for m in _mappers(owner, "oidc-audience-mapper")
            if m["config"].get("included.custom.audience") == AUDIENCE
        ]
        assert audiences, client["clientId"]
        assert all(a["access.token.claim"] == "true" for a in audiences)


def test_T_P2_44_tokens_carry_subject_and_realm_roles(realm: dict[str, Any]) -> None:
    scopes = _scopes(realm)
    for client in _people_clients(realm):
        owners = [client, *(scopes[name] for name in client["defaultClientScopes"])]
        mapper_types = {m["protocolMapper"] for o in owners for m in o.get("protocolMappers", [])}
        assert {"oidc-sub-mapper", "oidc-usermodel-realm-role-mapper"} <= mapper_types


def test_T_P2_44_platform_realm_requires_mfa_for_every_user() -> None:
    realm = _realm("platform-realm.json")
    actions = {a["alias"]: a for a in realm["requiredActions"]}
    assert actions["CONFIGURE_TOTP"]["enabled"] is True
    assert actions["CONFIGURE_TOTP"]["defaultAction"] is True
    assert {r["name"] for r in realm["roles"]["realm"]} >= {"platform_admin"}
    assert {c["clientId"] for c in _people_clients(realm)} == {
        "platform-console",
        "appointments-cli",
        "langfuse",  # DEPLOYMENT.md 9: platform admins sign in to Langfuse (Phase 9)
    }


def test_T_P2_44_customers_realm_requires_mfa_for_company_admins() -> None:
    realm = _realm("customers-realm.json")
    actions = {a["alias"]: a for a in realm["requiredActions"]}
    assert actions["CONFIGURE_TOTP"]["enabled"] is True

    flows = {f["alias"]: f for f in realm["authenticationFlows"]}
    configs = {c["alias"]: c["config"] for c in realm["authenticatorConfig"]}

    def executions(alias: str) -> list[dict[str, Any]]:
        found = []
        for execution in flows[alias]["authenticationExecutions"]:
            found.append(execution)
            if execution.get("authenticatorFlow"):
                found.extend(executions(execution["flowAlias"]))
        return found

    browser = executions(realm["browserFlow"])
    role_conditions = [
        e
        for e in browser
        if e.get("authenticator") == "conditional-user-role"
        and configs[e["authenticatorConfig"]]["condUserRole"] == "company_admin"
        and configs[e["authenticatorConfig"]].get("negate", "false") == "false"
    ]
    assert role_conditions
    otp = [e for e in browser if e.get("authenticator") == "auth-otp-form"]
    assert any(e["requirement"] == "REQUIRED" for e in otp)


def test_T_P2_44_customers_realm_has_organizations_with_ids_in_tokens() -> None:
    realm = _realm("customers-realm.json")
    assert realm["organizationsEnabled"] is True
    assert {r["name"] for r in realm["roles"]["realm"]} >= {"company_admin", "staff"}
    organization = _scopes(realm)["organization"]
    (mapper,) = _mappers(organization, "oidc-organization-membership-mapper")
    assert mapper["config"]["addOrganizationId"] == "true"
    assert mapper["config"]["claim.name"] == "organization"
    assert mapper["config"]["access.token.claim"] == "true"
    people = _people_clients(realm)
    assert {c["clientId"] for c in people} == {"admin-console", "appointments-cli"}
    for client in people:
        assert "organization" in client["defaultClientScopes"], client["clientId"]


def test_T_P2_44_cli_client_uses_device_grant_only() -> None:
    for file in PRODUCTION_REALMS:
        (cli,) = [c for c in _realm(file)["clients"] if c["clientId"] == "appointments-cli"]
        assert cli["publicClient"] is True
        assert cli["standardFlowEnabled"] is False
        assert cli["attributes"]["oauth2.device.authorization.grant.enabled"] == "true"


def test_T_P2_44_only_the_test_realm_may_enable_direct_grants() -> None:
    test_realm = _realm("test-realm.json")
    assert test_realm["realm"] == "test"
    direct = [c["clientId"] for c in test_realm["clients"] if c.get("directAccessGrantsEnabled")]
    assert direct == ["test-client"]


ADMIN_CLIENT_ROLES = {
    "platform-realm.json": {"manage-users", "view-users", "query-users"},
    "customers-realm.json": {
        "manage-users",
        "view-users",
        "query-users",
        "manage-organizations",
        "view-organizations",
    },
}


@pytest.mark.parametrize("file", sorted(ADMIN_CLIENT_ROLES))
def test_T_P2_44_admin_service_account_is_confidential_and_least_privilege(file: str) -> None:
    realm = _realm(file)
    (client,) = [c for c in realm["clients"] if c["clientId"] == "appointments-admin"]
    assert client["publicClient"] is False
    assert client["serviceAccountsEnabled"] is True
    assert client["standardFlowEnabled"] is False
    assert client["attributes"]["oauth2.device.authorization.grant.enabled"] == "false"
    assert "secret" not in client  # set per environment from SOPS, never in git
    # Keycloak 26.8+: admin API tokens need the `kc-admin-api` scope and its audience mapper.
    assert "kc-admin-api" in client["defaultClientScopes"]
    admin_scope = _scopes(realm)["kc-admin-api"]
    assert _mappers(admin_scope, "oidc-admin-api-audience-mapper")
    assert _mappers(client, "oidc-usermodel-client-role-mapper")
    (account,) = [
        u for u in realm.get("users", []) if u.get("serviceAccountClientId") == "appointments-admin"
    ]
    assert set(account["clientRoles"]["realm-management"]) == ADMIN_CLIENT_ROLES[file]
    assert account.get("realmRoles", []) == []
    # Only the service account: people are never managed through realm files.
    assert [u["username"] for u in realm["users"]] == ["service-account-appointments-admin"]
