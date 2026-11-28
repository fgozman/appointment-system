"""T-D-03: `docker compose config` succeeds for every compose file; every long-running
service has a healthcheck, resource limits, a restart policy, a pinned image digest, and
publishes no port except those of DEPLOYMENT.md 4 (3.3 for local development).

Every compose file in the repository must be listed here, so a new file cannot skip the
rules. One-shot services (`restart: "no"`) need no healthcheck or limits but are pinned.
"""

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]
COMPOSE = ROOT / "deploy" / "compose"
PINNED = re.compile(r"^[\w.:/-]+:[\w.-]+@sha256:[0-9a-f]{64}$")
DIGEST_ONLY = re.compile(r"^[\w./-]+@sha256:[0-9a-f]{64}$")  # MinIO ships only `latest` (3.3)
DIGEST = "0" * 64
REGISTRY = "registry.example.eu"
APP_IP = "10.0.1.11"
OPS_IP = "10.0.0.5"
EDGE_CIDR = "10.0.0.0/16"

pytestmark = [pytest.mark.docker, requires_docker]


@dataclass(frozen=True)
class ComposeFile:
    files: tuple[str, ...]
    # service -> allowed (host_ip, published, target); None host_ip means all interfaces.
    published: dict[str, set[tuple[str | None, int, int]]] = field(default_factory=dict)
    profiles: tuple[str, ...] = ()
    any_localhost_port: bool = False  # 3.3: local development publishes on 127.0.0.1 only
    built: frozenset[str] = frozenset()  # built locally from app.Dockerfile (dev only)


FILES = {
    "dev": ComposeFile(
        ("docker-compose.yml",),
        profiles=("config", "worker", "langfuse", "mail"),
        any_localhost_port=True,
        built=frozenset({"worker"}),
    ),
    "dev-direct": ComposeFile(
        ("deploy/compose/compose.dev.yml",),
        profiles=("config", "worker", "langfuse", "mail"),
        any_localhost_port=True,
        built=frozenset({"worker"}),
    ),
    "app": ComposeFile(
        ("deploy/compose/compose.app.yml",),
        published={
            "api": {(APP_IP, 8000, 8000)},
            "worker": {(APP_IP, 9100, 9100)},
            # 8080 for the load balancer, 9000 health/metrics, 7800/57800 cluster (4).
            "keycloak": {
                (APP_IP, 8080, 8080),
                (APP_IP, 9000, 9000),
                (APP_IP, 7800, 7800),
                (APP_IP, 57800, 57800),
            },
            "node-exporter": {(APP_IP, 9101, 9101)},
        },
    ),
    "migrate": ComposeFile(("deploy/compose/compose.migrate.yml",)),
    "ops": ComposeFile(
        ("deploy/compose/compose.ops.yml",),
        published={
            "langfuse-web": {(OPS_IP, 3000, 3000)},
            "loki": {(OPS_IP, 3100, 3100)},
            "grafana": {(OPS_IP, 3001, 3000)},
        },
    ),
    "staging": ComposeFile(
        ("deploy/compose/compose.staging.yml",),
        published={"caddy": {(None, 80, 80), (None, 443, 443)}},
    ),
    "ops-on-staging": ComposeFile(
        ("deploy/compose/compose.ops.yml", "deploy/compose/compose.ops.staging.yml"),
        published={
            "langfuse-web": {(OPS_IP, 3000, 3000)},
            "loki": {(OPS_IP, 3100, 3100)},
            "grafana": {(OPS_IP, 3001, 3000)},
        },
    ),
}


def environment(tmp: Path) -> dict[str, str]:
    """Values the deploy provides: images by digest, private IPs, rendered files."""
    for role in ("api", "worker", "migrate", "keycloak", "keycloak_config", "db_roles"):
        (tmp / f"{role}.env").write_text("")
    for name in ("ops.env", "postgres.env", "backup.env", "caddy.env"):
        (tmp / name).write_text("")
    (tmp / "realms").mkdir(exist_ok=True)
    (tmp / "prometheus.yml").write_text("")
    return {
        "DOMAIN": "example.eu",
        "SECRETS_DIR": str(tmp),
        "OPS_ENV_FILE": str(tmp / "ops.env"),
        "REALMS_DIR": str(tmp / "realms"),
        "PROMETHEUS_CONFIG": str(tmp / "prometheus.yml"),
        "APP_PRIVATE_IP": APP_IP,
        "OPS_PRIVATE_IP": OPS_IP,
        "EDGE_CIDR": EDGE_CIDR,
        "APP_IMAGE": f"{REGISTRY}/appointments:abc123@sha256:{DIGEST}",
        "KEYCLOAK_IMAGE": f"{REGISTRY}/appointments-keycloak:26.8.2-abc123@sha256:{DIGEST}",
        "CADDY_IMAGE": f"{REGISTRY}/appointments-caddy:2.11.9-abc123@sha256:{DIGEST}",
        "BACKUP_IMAGE": f"{REGISTRY}/appointments-backup:abc123@sha256:{DIGEST}",
    }


def config(name: str, env: dict[str, str]) -> dict[str, Any]:
    spec = FILES[name]
    args = [arg for path in spec.files for arg in ("--file", str(ROOT / path))]
    args += [arg for profile in spec.profiles for arg in ("--profile", profile)]
    result: dict[str, Any] = json.loads(
        docker("compose", *args, "config", "--format", "json", timeout=60, env=env)
    )
    return result


@pytest.fixture(scope="module")
def env(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    return environment(tmp_path_factory.mktemp("compose"))


def test_T_D_03_every_compose_file_is_covered() -> None:
    listed = {path for spec in FILES.values() for path in spec.files}
    found = {str(p.relative_to(ROOT)) for p in COMPOSE.glob("*.yml")} | {"docker-compose.yml"}
    assert found == listed


def _one_shot(service: dict[str, Any]) -> bool:
    return bool(service.get("restart", "no") == "no")


@pytest.mark.parametrize("name", sorted(FILES))
def test_T_D_03_compose_file_follows_the_service_rules(name: str, env: dict[str, str]) -> None:
    spec = FILES[name]
    services: dict[str, Any] = config(name, env)["services"]
    problems: list[str] = []
    for service_name, service in services.items():
        image = service.get("image", "")
        if service_name in spec.built:
            if "build" not in service:
                problems.append(f"{service_name}: expected a local build")
        elif not (PINNED.match(image) or DIGEST_ONLY.match(image)):
            problems.append(f"{service_name}: image not pinned by digest: {image!r}")
        if _one_shot(service):
            continue
        if service["restart"] != "unless-stopped":
            problems.append(f"{service_name}: restart {service['restart']!r}")
        test = (service.get("healthcheck") or {}).get("test")
        if not test or test == ["NONE"]:
            problems.append(f"{service_name}: no healthcheck")
        limits = service.get("deploy", {}).get("resources", {}).get("limits", {})
        if not (float(limits.get("cpus", 0)) > 0 and int(limits.get("memory", 0)) > 0):
            problems.append(f"{service_name}: no cpu/memory limits")
    assert problems == []


@pytest.mark.parametrize("name", sorted(FILES))
def test_T_D_03_only_section_4_ports_are_published(name: str, env: dict[str, str]) -> None:
    spec = FILES[name]
    services: dict[str, Any] = config(name, env)["services"]
    published = {
        service_name: {
            (p.get("host_ip"), int(p["published"]), int(p["target"])) for p in service["ports"]
        }
        for service_name, service in services.items()
        if service.get("ports")
    }
    if spec.any_localhost_port:
        assert all(ip == "127.0.0.1" for ports in published.values() for ip, _, _ in ports)
    else:
        assert published == spec.published


@pytest.mark.parametrize("name", ["app", "migrate", "staging"])
def test_T_D_03_app_images_are_required_by_digest(name: str, env: dict[str, str]) -> None:
    partial = {k: v for k, v in env.items() if k != "APP_IMAGE"}
    with pytest.raises(AssertionError, match="APP_IMAGE"):
        config(name, partial)


@pytest.mark.parametrize(("name", "services", "trusted"), [
    ("app", ("api",), EDGE_CIDR),
    ("staging", ("api-1", "api-2"), "*"),
])  # fmt: skip
def test_T_D_03_api_trusts_forwarded_headers_from_the_edge_only(
    name: str, services: tuple[str, ...], trusted: str, env: dict[str, str]
) -> None:
    """DEPLOYMENT.md 10: the client address comes from the edge's X-Forwarded-For."""
    found = config(name, env)["services"]
    assert {found[s]["environment"]["FORWARDED_ALLOW_IPS"] for s in services} == {trusted}


def test_T_D_03_app_requires_the_edge_addresses(env: dict[str, str]) -> None:
    partial = {k: v for k, v in env.items() if k != "EDGE_CIDR"}
    with pytest.raises(AssertionError, match="EDGE_CIDR"):
        config("app", partial)
