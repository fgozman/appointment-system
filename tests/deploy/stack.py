"""A local staging-like stack (decision 7 of Phase 10): `compose.staging.yml` with the
images built from this checkout, throwaway secrets, realm files rendered for staging and
Caddy on internal TLS at unprivileged host ports. The `staging` tests run against it unless
`STAGING_API_URL` / `STAGING_AUTH_URL` point at the real staging environment.
"""

import base64
import json
import os
import socket
import ssl
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from scripts import render_config
from tests.deploy.docker import docker
from tests.fakes.random import FakeRandomSource

ROOT = Path(__file__).resolve().parents[2]
STAGING = ROOT / "deploy" / "compose" / "compose.staging.yml"
DOMAIN = "staging.test"
PROJECT = "appointments-staging-test"
HTTP_PORT = 18080
HTTPS_PORT = 18443
IMAGES = {
    "APP_IMAGE": ("appointments:stack", "deploy/docker/app.Dockerfile"),
    "KEYCLOAK_IMAGE": ("appointments-keycloak:stack", "deploy/docker/keycloak.Dockerfile"),
    "CADDY_IMAGE": ("appointments-caddy:stack", "deploy/docker/caddy.Dockerfile"),
    "BACKUP_IMAGE": ("appointments-backup:stack", "deploy/docker/backup.Dockerfile"),
}
ONE_SHOTS = ("migrate", "db-roles", "keycloak-config")
TEST_USER = "admin@acme-clinic.test"
TEST_PASSWORD = "test-only-password"


def build_images() -> dict[str, str]:
    for tag, dockerfile in IMAGES.values():
        docker(
            "build", "--file", str(ROOT / dockerfile), "--tag", tag,
            "--build-arg", "GIT_SHA=stack", str(ROOT), timeout=2400,
        )  # fmt: skip
    return {variable: tag for variable, (tag, _) in IMAGES.items()}


def write_secrets(directory: Path, seed: int = 10) -> dict[str, str]:
    """Per-role env files as `render_config.py env` writes them (DEPLOYMENT.md 6.3)."""
    random = FakeRandomSource(seed)
    pw = {name: random.token(24) for name in (
        "postgres", "owner", "keycloak", "api", "jobs", "platform", "readonly", "kc_admin",
    )}  # fmt: skip
    url = "postgresql+asyncpg://{}:{}@postgres:5432/appointments"
    document = {
        "common": {
            "WEBHOOK_SECRET_ENCRYPTION_KEY": base64.b64encode(bytes(range(32))).decode(),
        },
        "api": {
            "DATABASE_URL": url.format("app_api", pw["api"]),
            "PLATFORM_DATABASE_URL": url.format("app_platform", pw["platform"]),
            "KEYCLOAK_ADMIN_CLIENT_SECRET": random.token(32),
        },
        "worker": {"DATABASE_URL": url.format("app_jobs", pw["jobs"])},
        "migrate": {"DATABASE_URL": url.format("app_owner", pw["owner"])},
        "postgres": {
            "POSTGRES_PASSWORD": pw["postgres"],
            "APP_OWNER_PASSWORD": pw["owner"],
            "KEYCLOAK_DB_PASSWORD": pw["keycloak"],
        },
        "db_roles": {
            "PGHOST": "postgres",
            "PGUSER": "postgres",
            "PGPASSWORD": pw["postgres"],
            "PGDATABASE": "appointments",
            "APP_API_PASSWORD": pw["api"],
            "APP_JOBS_PASSWORD": pw["jobs"],
            "APP_PLATFORM_PASSWORD": pw["platform"],
            "APP_READONLY_PASSWORD": pw["readonly"],
        },
        "keycloak": {
            "KC_DB_URL": "jdbc:postgresql://postgres:5432/keycloak",
            "KC_DB_USERNAME": "keycloak",
            "KC_DB_PASSWORD": pw["keycloak"],
            "KC_BOOTSTRAP_ADMIN_USERNAME": "bootstrap-admin",
            "KC_BOOTSTRAP_ADMIN_PASSWORD": pw["kc_admin"],
        },
        "keycloak_config": {
            "KEYCLOAK_USER": "bootstrap-admin",
            "KEYCLOAK_PASSWORD": pw["kc_admin"],
        },
    }
    render_config.render_env(document, directory)
    return pw


@dataclass
class LocalStack:
    env: dict[str, str]
    directory: Path
    root_ca: Path | None = None
    passwords: dict[str, str] = field(default_factory=dict)

    def compose(self, *args: str, check: bool = True, timeout: float = 900) -> str:
        return docker(
            "compose", "--project-name", PROJECT, "--file", str(STAGING), *args,
            check=check, timeout=timeout, env=self.env,
        )  # fmt: skip

    def services(self) -> list[dict[str, Any]]:
        out = self.compose("ps", "--all", "--format", "json")
        lines = [line for line in out.splitlines() if line.strip()]
        return [json.loads(line) for line in lines]

    def psql(self, sql: str, database: str = "appointments") -> str:
        return self.compose(
            "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", database,
            "-At", "-v", "ON_ERROR_STOP=1", "-c", sql,
        ).strip()  # fmt: skip

    def client(self) -> httpx.Client:
        assert self.root_ca is not None
        return edge_client(ssl.create_default_context(cafile=str(self.root_ca)))


def edge_client(context: ssl.SSLContext | bool) -> httpx.Client:
    return httpx.Client(verify=context, timeout=30, follow_redirects=False)


def edge_url(host: str, path: str, scheme: str = "https") -> tuple[str, dict[str, Any]]:
    """URL on 127.0.0.1 with the virtual host in Host and SNI (no DNS for *.staging.test)."""
    port = HTTPS_PORT if scheme == "https" else HTTP_PORT
    name = f"{host}.{DOMAIN}"
    extensions = {"sni_hostname": name} if scheme == "https" else {}
    return f"{scheme}://127.0.0.1:{port}{path}", {
        "headers": {"Host": name},
        "extensions": extensions,
    }


def port_open(host: str, port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(2)
        return sock.connect_ex((host, port)) == 0


def start(directory: Path) -> Iterator[LocalStack]:
    images = build_images()
    secrets_dir = directory / "secrets"
    passwords = write_secrets(secrets_dir)
    realms = directory / "realms"
    render_config.render_realms("staging", DOMAIN, realms)
    env = {
        **images,
        "DOMAIN": DOMAIN,
        "SECRETS_DIR": str(secrets_dir),
        "REALMS_DIR": str(realms),
        "CADDY_TLS": "internal",
        "EDGE_HTTP_PORT": str(HTTP_PORT),
        "EDGE_HTTPS_PORT": str(HTTPS_PORT),
        "EDGE_RATE_LIMIT_PER_MINUTE": "100000",  # load tests run from one address
        "APP_ENV": "staging",
    }
    stack = LocalStack(env, directory, passwords=passwords)
    stack.compose("down", "--volumes", "--remove-orphans", check=False)
    try:
        stack.compose("up", "--detach", "--wait", "--wait-timeout", "900", timeout=1200)
        wait_for_one_shots(stack)
        root_ca = directory / "caddy-root.crt"
        stack.compose("cp", "caddy:/data/caddy/pki/authorities/local/root.crt", str(root_ca))
        stack.root_ca = root_ca
        wait_for_edge(stack)
        yield stack
    finally:
        if not os.environ.get("KEEP_STAGING_STACK"):
            stack.compose("down", "--volumes", "--remove-orphans", check=False, timeout=300)


def wait_for_one_shots(stack: LocalStack, seconds: float = 600) -> None:
    """`up --wait` skips one-shots nobody depends on (keycloak-config): wait for each exit."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        states = {s["Service"]: s for s in stack.services() if s["Service"] in ONE_SHOTS}
        if len(states) == len(ONE_SHOTS) and all(s["State"] == "exited" for s in states.values()):
            failed = {n: s["ExitCode"] for n, s in states.items() if s["ExitCode"] != 0}
            assert not failed, f"one-shot services failed: {failed}"
            return
        time.sleep(2)
    raise AssertionError("one-shot services did not finish in time")


def wait_for_edge(stack: LocalStack, seconds: float = 180) -> None:
    deadline = time.monotonic() + seconds
    with stack.client() as client:
        while time.monotonic() < deadline:
            try:
                api_url, api_kw = edge_url("api", "/ready")
                auth_url, auth_kw = edge_url("auth", "/realms/test")
                if (
                    client.get(api_url, **api_kw).status_code == 200
                    and client.get(auth_url, **auth_kw).status_code == 200
                ):
                    return
            except httpx.HTTPError:
                pass
            time.sleep(2)
    raise AssertionError("the edge did not route to api and auth in time")
