"""DEPLOYMENT.md 19.2 Phase 9: `compose.ops.yml` for the ops VM (Langfuse, Prometheus, Loki,
Grafana, Alertmanager, exporters, Alloy), checked with `docker compose config` against the
service rules of DEPLOYMENT.md 5.3, 9, 13 and 16 (pinned digests, healthchecks, limits,
restart policy, private ports only, secrets from the env file)."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]
OPS = ROOT / "deploy" / "compose" / "compose.ops.yml"
PINNED = re.compile(r"^[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}$")
SERVICES = {
    "langfuse-web",
    "langfuse-worker",
    "clickhouse",
    "valkey",
    "prometheus",
    "alertmanager",
    "loki",
    "grafana",
    "blackbox-exporter",
    "postgres-exporter",
    "node-exporter",
    "alloy",
    "backup",
}
PRIVATE_IP = "10.0.0.5"
BACKUP_IMAGE = "registry.example.eu/appointments-backup:abc123@sha256:" + "0" * 64
SECRET_VARIABLES = {
    "DATABASE_URL",
    "CLICKHOUSE_PASSWORD",
    "REDIS_AUTH",
    "SALT",
    "ENCRYPTION_KEY",
    "NEXTAUTH_SECRET",
    "AUTH_KEYCLOAK_CLIENT_SECRET",
    "LANGFUSE_S3_EVENT_UPLOAD_SECRET_ACCESS_KEY",
    "LANGFUSE_S3_MEDIA_UPLOAD_SECRET_ACCESS_KEY",
    "DATA_SOURCE_NAME",
    "GF_SECURITY_ADMIN_PASSWORD",
    "LOKI_S3_SECRET_ACCESS_KEY",
}
# DEPLOYMENT.md 4: app VMs push traces (3000) and logs (3100); admins reach Grafana over VPN.
PUBLISHED = {"langfuse-web": ("3000", 3000), "loki": ("3100", 3100), "grafana": ("3001", 3000)}

pytestmark = [pytest.mark.docker, requires_docker]


@pytest.fixture(scope="module")
def services(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    env_file = tmp_path_factory.mktemp("ops") / "ops.env"
    env_file.write_text("")
    (env_file.parent / "backup.env").write_text("")
    result = json.loads(
        docker(
            "compose",
            "--file",
            str(OPS),
            "config",
            "--format",
            "json",
            timeout=60,
            env={
                "OPS_ENV_FILE": str(env_file),
                "OPS_PRIVATE_IP": PRIVATE_IP,
                "SECRETS_DIR": str(env_file.parent),
                "BACKUP_IMAGE": BACKUP_IMAGE,
            },
        )
    )
    found: dict[str, Any] = result["services"]
    return found


def test_P9_ops_compose_defines_the_ops_vm_stack(services: dict[str, Any]) -> None:
    assert set(services) == SERVICES


def test_P9_every_ops_service_is_pinned_limited_healthy_and_restarting(
    services: dict[str, Any],
) -> None:
    for name, service in services.items():
        assert PINNED.match(service["image"]), (name, service["image"])
        assert service["restart"] == "unless-stopped", name
        assert service["healthcheck"]["test"], name
        limits = service["deploy"]["resources"]["limits"]
        assert float(limits["cpus"]) > 0, name
        assert int(limits["memory"]) > 0, name
        assert "no-new-privileges:true" in service.get("security_opt", []), name


def test_P9_only_langfuse_loki_and_grafana_publish_on_the_private_ip(
    services: dict[str, Any],
) -> None:
    published = {
        name: [(p["host_ip"], p["published"], p["target"]) for p in service["ports"]]
        for name, service in services.items()
        if service.get("ports")
    }
    assert published == {
        name: [(PRIVATE_IP, host, container)] for name, (host, container) in PUBLISHED.items()
    }


def test_P9_secrets_come_from_the_env_file_not_the_compose_file(
    services: dict[str, Any],
) -> None:
    for name, service in services.items():
        inline = set(service.get("environment") or {}) & SECRET_VARIABLES
        assert not inline, (name, inline)
    raw = yaml.safe_load(OPS.read_text())["services"]  # config folds env_file into environment
    for name in ("langfuse-web", "langfuse-worker", "clickhouse", "postgres-exporter", "loki"):
        assert raw[name]["env_file"] == [{"path": "${OPS_ENV_FILE:-/run/appointments/ops.env}"}]


def test_P9_langfuse_signs_in_through_keycloak_only(services: dict[str, Any]) -> None:
    env = services["langfuse-web"]["environment"]
    assert env["AUTH_DISABLE_USERNAME_PASSWORD"] == "true"
    assert env["AUTH_DISABLE_SIGNUP"] == "true"
    assert env["AUTH_KEYCLOAK_ISSUER"].endswith("/realms/platform")
    assert env["TELEMETRY_ENABLED"] == "false"
    assert services["langfuse-web"]["image"].startswith("langfuse/langfuse:3.")
    assert services["langfuse-worker"]["image"].startswith("langfuse/langfuse-worker:3.")


def test_P9_prometheus_keeps_30_days_and_loads_the_tested_rules(services: dict[str, Any]) -> None:
    prometheus = services["prometheus"]
    assert "--storage.tsdb.retention.time=30d" in prometheus["command"]
    mounts = {v["target"]: v for v in prometheus["volumes"]}
    assert mounts["/etc/prometheus/alerts.yml"]["read_only"] is True
    assert mounts["/etc/prometheus/prometheus.yml"]["read_only"] is True
    grafana = {v["target"] for v in services["grafana"]["volumes"]}
    assert {"/etc/grafana/provisioning", "/var/lib/grafana/dashboards"} <= grafana
