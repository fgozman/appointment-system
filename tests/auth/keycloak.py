"""A throwaway Keycloak container importing the repository's realm files (T-P2-43)."""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
from testcontainers.core.container import DockerContainer

KEYCLOAK_IMAGE = (
    "quay.io/keycloak/keycloak:26.8.2"
    "@sha256:7e66a96e4739239070aeaf72e4c5decf0f7f682cfc725b9f7ea2b336eaba38b3"
)
REALM_DIR = Path(__file__).resolve().parents[2] / "deploy" / "keycloak"
REALMS = ("platform", "customers", "test")


@contextmanager
def keycloak(timeout: float = 240) -> Iterator[str]:
    """Base URL of a Keycloak in dev mode with every realm file imported."""
    container = (
        DockerContainer(KEYCLOAK_IMAGE)
        .with_command("start-dev --import-realm")
        .with_env("KC_BOOTSTRAP_ADMIN_USERNAME", "admin")
        .with_env("KC_BOOTSTRAP_ADMIN_PASSWORD", "admin-test-only")
        .with_env("KC_HEALTH_ENABLED", "true")
        .with_volume_mapping(str(REALM_DIR), "/opt/keycloak/data/import", "ro")
        .with_exposed_ports(8080)
    )
    with container:
        base = f"http://{container.get_container_host_ip()}:{container.get_exposed_port(8080)}"
        deadline = time.monotonic() + timeout
        while True:
            try:
                if all(
                    httpx.get(f"{base}/realms/{realm}/.well-known/openid-configuration").is_success
                    for realm in REALMS
                ):
                    break
            except httpx.TransportError:
                pass
            if time.monotonic() > deadline:
                logs = container.get_logs()[0].decode(errors="replace")[-6000:]
                raise TimeoutError(f"Keycloak did not import the realms:\n{logs}")
            time.sleep(2)
        yield base
