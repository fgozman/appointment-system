"""T-D-06: keycloak-config-cli applies the realm files; a second run changes nothing;
manually added drift is reverted (DEPLOYMENT.md 8, 19)."""

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from testcontainers.core.container import DockerContainer
from testcontainers.core.network import Network

from tests.auth.keycloak import KEYCLOAK_IMAGE, REALM_DIR
from tests.deploy.docker import docker, requires_docker

pytestmark = [pytest.mark.docker, pytest.mark.slow, requires_docker]

ROOT = Path(__file__).resolve().parents[2]
REALMS = ("platform", "customers")
ADMIN_PASSWORD = "admin-test-only"


def _compose_config_cli() -> dict[str, Any]:
    config = json.loads(
        docker(
            "compose",
            "--file",
            str(ROOT / "deploy/compose/compose.dev.yml"),
            "--profile",
            "config",
            "config",
            "--format",
            "json",
            timeout=60,
        )
    )
    service: dict[str, Any] = config["services"]["keycloak-config"]
    return service


@pytest.fixture(scope="module")
def keycloak() -> Iterator[tuple[str, str]]:
    """(host URL, docker network name) of an empty Keycloak."""
    with Network() as network:
        container = (
            DockerContainer(KEYCLOAK_IMAGE)
            .with_command("start-dev")
            .with_env("KC_BOOTSTRAP_ADMIN_USERNAME", "admin")
            .with_env("KC_BOOTSTRAP_ADMIN_PASSWORD", ADMIN_PASSWORD)
            .with_network(network)
            .with_network_aliases("keycloak")
            .with_exposed_ports(8080)
        )
        with container:
            base = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"
            deadline = time.monotonic() + 240
            while True:
                try:
                    if httpx.get(f"{base}/realms/master").is_success:
                        break
                except httpx.TransportError:
                    pass
                assert time.monotonic() < deadline, "Keycloak did not start"
                time.sleep(2)
            yield base, network.name


def _apply(network: str) -> str:
    """Run the compose-defined keycloak-config-cli once against the test Keycloak."""
    service = _compose_config_cli()
    env = {
        **service["environment"],
        "KEYCLOAK_PASSWORD": ADMIN_PASSWORD,
        "IMPORT_FILES_LOCATIONS": ",".join(f"/config/{r}-realm.json" for r in REALMS),
    }
    args = ["run", "--rm", "--network", network, "-v", f"{REALM_DIR}:/config:ro"]
    for name, value in env.items():
        args += ["-e", f"{name}={value}"]
    return docker(*args, service["image"], timeout=300)


def _admin(base: str) -> httpx.Client:
    token = httpx.post(
        f"{base}/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": "admin",
            "password": ADMIN_PASSWORD,
        },
    ).json()["access_token"]
    return httpx.Client(
        base_url=f"{base}/admin/realms", headers={"Authorization": f"Bearer {token}"}
    )


def _snapshot(base: str) -> dict[str, Any]:
    with _admin(base) as admin:
        return {
            realm: {
                "realm": admin.get(f"/{realm}").json(),
                "clients": sorted(
                    admin.get(f"/{realm}/clients").json(), key=lambda c: c["clientId"]
                ),
                "scopes": sorted(
                    admin.get(f"/{realm}/client-scopes").json(), key=lambda s: s["name"]
                ),
                "flows": sorted(
                    admin.get(f"/{realm}/authentication/flows").json(), key=lambda f: f["alias"]
                ),
            }
            for realm in REALMS
        }


def _client(admin: httpx.Client, realm: str, client_id: str) -> dict[str, Any]:
    (client,) = admin.get(f"/{realm}/clients", params={"clientId": client_id}).json()
    return dict(client)


def test_T_D_06_realm_files_apply_idempotently_and_revert_drift(keycloak: tuple[str, str]) -> None:
    base, network = keycloak
    _apply(network)
    first = _snapshot(base)
    assert first["customers"]["realm"]["accessTokenLifespan"] == 300
    assert first["customers"]["realm"]["organizationsEnabled"] is True
    assert first["platform"]["realm"]["registrationAllowed"] is False
    assert {c["clientId"] for c in first["customers"]["clients"]} >= {
        "admin-console",
        "appointments-cli",
        "appointments-admin",
    }

    _apply(network)
    assert _snapshot(base) == first  # second run: no changes

    with _admin(base) as admin:
        admin.put("/customers", json={"accessTokenLifespan": 3600}).raise_for_status()
        console = _client(admin, "customers", "admin-console")
        admin.put(
            f"/customers/clients/{console['id']}",
            json={**console, "directAccessGrantsEnabled": True},
        ).raise_for_status()
        assert admin.get("/customers").json()["accessTokenLifespan"] == 3600

    _apply(network)
    with _admin(base) as admin:
        assert admin.get("/customers").json()["accessTokenLifespan"] == 300
        assert _client(admin, "customers", "admin-console")["directAccessGrantsEnabled"] is False
