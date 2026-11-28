"""Local stack (DEPLOYMENT.md 3.3): compose.dev.yml with PostgreSQL 16."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.db import POSTGRES_IMAGE
from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]
PINNED = re.compile(r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")

pytestmark = [pytest.mark.docker, requires_docker]


def _config(path: Path, *profiles: str) -> dict[str, Any]:
    flags = [arg for profile in profiles for arg in ("--profile", profile)]
    result: dict[str, Any] = json.loads(
        docker("compose", "--file", str(path), *flags, "config", "--format", "json", timeout=60)
    )
    return result


@pytest.mark.parametrize("path", ["docker-compose.yml", "deploy/compose/compose.dev.yml"])
def test_dev_compose_defines_pinned_postgres_16(path: str) -> None:
    services = _config(ROOT / path)["services"]
    postgres = services["postgres"]
    assert PINNED.match(postgres["image"]), postgres["image"]
    assert postgres["image"] == POSTGRES_IMAGE
    assert postgres["healthcheck"]["test"]
    assert postgres["restart"] == "unless-stopped"
    ports = postgres["ports"]
    assert [(p["host_ip"], p["published"], p["target"]) for p in ports] == [
        ("127.0.0.1", "5432", 5432)
    ]


@pytest.mark.parametrize("path", ["docker-compose.yml", "deploy/compose/compose.dev.yml"])
def test_T_D_06_dev_compose_runs_keycloak_with_the_realm_files(path: str) -> None:
    from tests.auth.keycloak import KEYCLOAK_IMAGE, REALM_DIR

    services = _config(ROOT / path)["services"]
    keycloak = services["keycloak"]
    assert keycloak["image"] == KEYCLOAK_IMAGE
    assert keycloak["command"] == ["start-dev", "--import-realm"]
    assert keycloak["healthcheck"]["test"]
    assert keycloak["restart"] == "unless-stopped"
    assert [(p["host_ip"], p["published"], p["target"]) for p in keycloak["ports"]] == [
        ("127.0.0.1", "8080", 8080)
    ]
    mounts = {v["target"]: v for v in keycloak["volumes"]}
    assert mounts["/opt/keycloak/data/import"]["source"] == str(REALM_DIR)
    assert mounts["/opt/keycloak/data/import"]["read_only"] is True
    # A named volume over the whole data dir inherits the image's ownership (uid 1000);
    # one mounted at data/h2 would be root-owned and Keycloak could not start.
    assert mounts["/opt/keycloak/data"]["type"] == "volume"


@pytest.mark.parametrize("path", ["docker-compose.yml", "deploy/compose/compose.dev.yml"])
def test_T_D_06_dev_compose_has_a_one_shot_keycloak_config_cli(path: str) -> None:
    from tests.auth.keycloak import REALM_DIR

    config = _config(ROOT / path, "config")["services"]["keycloak-config"]
    assert PINNED.match(config["image"]), config["image"]
    assert config["image"].startswith("adorsys/keycloak-config-cli:")
    assert config["profiles"] == ["config"]  # runs only when asked for
    assert config["depends_on"]["keycloak"]["condition"] == "service_healthy"
    assert config["environment"]["IMPORT_CACHE_ENABLED"] == "false"  # always reapply: drift reverts
    assert config["environment"]["KEYCLOAK_URL"] == "http://keycloak:8080"
    assert {v["target"]: v["source"] for v in config["volumes"]}["/config"] == str(REALM_DIR)
    assert "ports" not in config


@pytest.mark.parametrize("path", ["docker-compose.yml", "deploy/compose/compose.dev.yml"])
def test_P5_dev_compose_has_a_worker_container(path: str) -> None:
    """DEPLOYMENT.md 19.2 Phase 5: the worker runs from the app image (`appointments
    worker`), healthy through its /metrics, publishing no ports (DEPLOYMENT.md 4)."""
    services = _config(ROOT / path, "worker")["services"]
    worker = services["worker"]
    assert worker["profiles"] == ["worker"]  # the API and worker run on the host by default
    assert worker["build"]["dockerfile"].endswith("deploy/docker/app.Dockerfile")
    assert worker["command"] == ["appointments", "worker"]
    assert worker["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert "ports" not in worker
    assert worker["restart"] == "unless-stopped"
    assert "9100/metrics" in " ".join(worker["healthcheck"]["test"])
    env = worker["environment"]
    assert env["DATABASE_URL"].startswith("postgresql+asyncpg://")
    assert env["WORKER_METRICS_PORT"] == "9100"
    assert worker["read_only"] is True
    assert "worker" not in _config(ROOT / path)["services"]


LANGFUSE_SERVICES = {
    "langfuse-web",
    "langfuse-worker",
    "langfuse-postgres",
    "langfuse-clickhouse",
    "langfuse-valkey",
    "langfuse-minio",
}
DIGEST_ONLY = re.compile(r"^[\w./-]+@sha256:[0-9a-f]{64}$")  # publisher ships only `latest`


@pytest.mark.parametrize("path", ["docker-compose.yml", "deploy/compose/compose.dev.yml"])
def test_T_P9_06_dev_compose_runs_langfuse_under_its_profile(path: str) -> None:
    """SPEC 15 Phase 9: Langfuse joins the local stack (`--profile langfuse`); the web UI and
    OTLP endpoint on 127.0.0.1:3000 (LANGFUSE_PORT), everything else unpublished; a
    project with local-only keys is created on first start."""
    services = _config(ROOT / path, "langfuse")["services"]
    assert set(services) >= LANGFUSE_SERVICES
    assert not LANGFUSE_SERVICES & set(_config(ROOT / path)["services"])  # opt-in
    for name in LANGFUSE_SERVICES:
        service = services[name]
        assert service["profiles"] == ["langfuse"], name
        assert PINNED.match(service["image"]) or DIGEST_ONLY.match(service["image"]), name
        assert service["healthcheck"]["test"], name
        assert service["restart"] == "unless-stopped", name
        if name != "langfuse-web":
            assert "ports" not in service, name
    web = services["langfuse-web"]
    assert web["image"].startswith("langfuse/langfuse:3.")
    assert [(p["host_ip"], p["published"], p["target"]) for p in web["ports"]] == [
        ("127.0.0.1", "3000", 3000)
    ]
    env = web["environment"]
    assert env["LANGFUSE_INIT_PROJECT_PUBLIC_KEY"] == "pk-lf-local"
    assert env["LANGFUSE_INIT_PROJECT_SECRET_KEY"] == "sk-lf-local"
    assert env["TELEMETRY_ENABLED"] == "false"
    assert services["langfuse-postgres"]["image"] == POSTGRES_IMAGE


@pytest.mark.parametrize("path", ["docker-compose.yml", "deploy/compose/compose.dev.yml"])
def test_P9_dev_compose_has_mailpit_for_local_email(path: str) -> None:
    services = _config(ROOT / path, "mail")["services"]
    mailpit = services["mailpit"]
    assert PINNED.match(mailpit["image"]), mailpit["image"]
    assert mailpit["profiles"] == ["mail"]
    assert [(p["host_ip"], p["published"], p["target"]) for p in mailpit["ports"]] == [
        ("127.0.0.1", "8025", 8025)
    ]
