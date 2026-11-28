"""Target of the `staging` tests (DEPLOYMENT.md 19.1, decision 7 of Phase 10).

With `STAGING_API_URL` set, the tests run against the real staging environment (from the
release pipeline, over WireGuard): `STAGING_AUTH_URL`, `SMOKE_*` (scripts/smoke_test.py),
`STAGING_DOCKER_HOST` (e.g. ssh://deploy@staging for container control) and
`STAGING_LOKI_URL` (collected logs). Without it they run against the local staging-like
stack (tests/deploy/stack.py) that `compose.staging.yml` builds from this checkout.
"""

import json
import os
import ssl
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from appointments.domain.api_keys import generate_api_key
from tests.deploy.docker import docker
from tests.deploy.stack import (
    DOMAIN,
    HTTP_PORT,
    HTTPS_PORT,
    PROJECT,
    ROOT,
    STAGING,
    TEST_PASSWORD,
    TEST_USER,
    LocalStack,
)
from tests.fakes.random import FakeRandomSource

NETWORK = "appointments-staging"


@dataclass
class StagingTarget:
    remote: bool
    api_url: str
    auth_url: str
    smoke_env: dict[str, str]
    local: LocalStack | None = None
    docker_host: str | None = None
    loki_url: str | None = None
    started_at: float = field(default_factory=time.time)

    # --- HTTP through the edge ------------------------------------------------------
    def verify(self) -> ssl.SSLContext | bool:
        if self.local is not None and self.local.root_ca is not None:
            return ssl.create_default_context(cafile=str(self.local.root_ca))
        return True

    def url(self, host: str, path: str, scheme: str = "https") -> tuple[str, dict[str, Any]]:
        """`host` is `api` or `auth`; locally the edge listens on 127.0.0.1."""
        base = self.api_url if host == "api" else self.auth_url
        if self.local is None:
            netloc = urlsplit(base).netloc
            return f"{scheme}://{netloc}{path}", {}
        name = urlsplit(base).hostname or ""
        port = HTTPS_PORT if scheme == "https" else HTTP_PORT
        extensions = {"sni_hostname": name} if scheme == "https" else {}
        return f"{scheme}://127.0.0.1:{port}{path}", {
            "headers": {"Host": name},
            "extensions": extensions,
        }

    def get(self, host: str, path: str, scheme: str = "https", **kwargs: Any) -> httpx.Response:
        url, extra = self.url(host, path, scheme)
        headers = {**extra.get("headers", {}), **kwargs.pop("headers", {})}
        with httpx.Client(verify=self.verify(), timeout=30, follow_redirects=False) as client:
            return client.get(url, headers=headers, extensions=extra.get("extensions"), **kwargs)

    def edge_address(self, host: str) -> tuple[str, int, str]:
        """(connect address, port, TLS server name)."""
        base = self.api_url if host == "api" else self.auth_url
        name = urlsplit(base).hostname or ""
        if self.local is not None:
            return "127.0.0.1", HTTPS_PORT, name
        return name, 443, name

    # --- containers -----------------------------------------------------------------
    def compose(self, *args: str, check: bool = True, timeout: float = 900) -> str:
        if self.local is not None:
            return self.local.compose(*args, check=check, timeout=timeout)
        env = {"DOCKER_HOST": self.docker_host or ""}
        return docker(
            "compose", "--env-file", str(ROOT / "deploy/env/staging.env"),
            "--file", str(STAGING), *args, check=check, timeout=timeout, env=env,
        )  # fmt: skip

    def psql(self, sql: str) -> str:
        return self.compose(
            "exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "appointments",
            "-At", "-v", "ON_ERROR_STOP=1", "-c", sql,
        ).strip()  # fmt: skip

    def logs(self, services: tuple[str, ...] = ()) -> str:
        """Container logs since the target was created (Loki on real staging)."""
        if self.loki_url:
            return _loki_logs(self.loki_url, self.started_at)
        since = str(int(self.started_at) - 5)
        return self.compose("logs", "--no-color", "--no-log-prefix", "--since", since, *services)

    # --- smoke ----------------------------------------------------------------------
    def run_smoke(self, env: dict[str, str] | None = None) -> tuple[int, list[dict[str, Any]]]:
        smoke_env = {**self.smoke_env, **(env or {})}
        if self.local is None:
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/smoke_test.py")],
                env=os.environ | smoke_env, capture_output=True, text=True, timeout=600,
                check=False,
            )  # fmt: skip
            return result.returncode, _lines(result.stdout)
        env_file = self.local.directory / f"smoke-{uuid.uuid4().hex[:6]}.env"
        env_file.write_text("".join(f"{k}={v}\n" for k, v in smoke_env.items()))
        env_file.chmod(0o600)
        assert self.local.root_ca is not None
        result = subprocess.run(
            [
                "docker", "run", "--rm", "--network", NETWORK, "--read-only",
                "--env-file", str(env_file),
                "--volume", f"{ROOT / 'scripts'}:/smoke:ro",
                "--volume", f"{self.local.root_ca}:/ca/root.crt:ro",
                self.local.env["APP_IMAGE"], "python", "/smoke/smoke_test.py",
            ],
            capture_output=True, text=True, timeout=600, check=False,
        )  # fmt: skip
        env_file.unlink()
        return result.returncode, _lines(result.stdout)


def _lines(output: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def _loki_logs(loki_url: str, since: float) -> str:
    params: dict[str, str | int] = {
        "query": '{env="staging"}',
        "start": int(since * 1e9),
        "limit": 5000,
        "direction": "forward",
    }
    response = httpx.get(f"{loki_url}/loki/api/v1/query_range", params=params, timeout=60)
    response.raise_for_status()
    streams = response.json()["data"]["result"]
    return "\n".join(value[1] for stream in streams for value in stream["values"])


def provision_smoke_company(stack: LocalStack | Callable[[str], str]) -> str:
    """What runbook R-01 does once per environment: a synthetic company with an API key
    (admin, booking, staff for the cancel, conversation for T-D-16 and the load test).
    Returns the key; only its hash is stored."""
    key = generate_api_key(FakeRandomSource(seed=77), "secret")
    sql = f"""
        WITH company AS (
          INSERT INTO companies (name, slug, default_language, idp_organization_id)
          VALUES ('Smoke Check', 'smoke-check', 'en', '{uuid.uuid4()}')
          ON CONFLICT (slug) DO UPDATE SET name = EXCLUDED.name RETURNING id
        ), admin AS (
          INSERT INTO company_users (company_id, idp_subject, email, roles, status)
          SELECT id, '{uuid.uuid4()}', 'smoke-admin@example.invalid', ARRAY['company_admin'],
                 'active'
          FROM company RETURNING id, company_id
        )
        INSERT INTO api_keys (company_id, name, kind, key_id, key_hash, scopes, expires_at,
                              created_by)
        SELECT company_id, 'Smoke', 'secret', '{key.key_id}', '\\x{key.key_hash.hex()}',
               ARRAY['admin', 'booking', 'staff', 'conversation'], '2099-01-01', id FROM admin
    """
    (stack.psql if isinstance(stack, LocalStack) else stack)(sql)
    return key.key


def main(argv: list[str]) -> None:
    """`python -m tests.deploy.staging smoke-key`: provision the smoke company in a running
    local stack (KEEP_STAGING_STACK=1) and print its API key (nightly schemathesis run)."""
    if argv != ["smoke-key"]:
        raise SystemExit("usage: python -m tests.deploy.staging smoke-key")

    def psql(sql: str) -> str:
        return docker(
            "exec", f"{PROJECT}-postgres-1", "psql", "-U", "postgres", "-d", "appointments",
            "-At", "-v", "ON_ERROR_STOP=1", "-c", sql,
        )  # fmt: skip

    print(provision_smoke_company(psql))


def local_target(stack: LocalStack) -> StagingTarget:
    api_key = provision_smoke_company(stack)
    readonly = stack.passwords["readonly"]
    smoke_env = {
        "SMOKE_API_URL": f"https://api.{DOMAIN}",
        "SMOKE_AUTH_URL": f"https://auth.{DOMAIN}",
        "SMOKE_CONNECT": "caddy:443",
        "SMOKE_CA_FILE": "/ca/root.crt",
        "SMOKE_API_KEY": api_key,
        "SMOKE_TEST_USER": TEST_USER,
        "SMOKE_TEST_PASSWORD": TEST_PASSWORD,
        "SMOKE_READONLY_DATABASE_URL": (
            f"postgresql://app_readonly:{readonly}@postgres:5432/appointments"
        ),
    }
    return StagingTarget(
        remote=False,
        api_url=f"https://api.{DOMAIN}",
        auth_url=f"https://auth.{DOMAIN}",
        smoke_env=smoke_env,
        local=stack,
    )


def remote_target() -> StagingTarget:
    smoke_env = {k: v for k, v in os.environ.items() if k.startswith("SMOKE_")}
    return StagingTarget(
        remote=True,
        api_url=os.environ["STAGING_API_URL"].rstrip("/"),
        auth_url=os.environ["STAGING_AUTH_URL"].rstrip("/"),
        smoke_env=smoke_env,
        docker_host=os.environ.get("STAGING_DOCKER_HOST"),
        loki_url=os.environ.get("STAGING_LOKI_URL"),
    )


def read_lines(path: Path) -> list[str]:
    return path.read_text().splitlines()


if __name__ == "__main__":
    main(sys.argv[1:])
