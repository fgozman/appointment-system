"""`scripts/render_config.py`: what the deploy renders per environment.

- `env` (DEPLOYMENT.md 6.3): per-role env files from the decrypted SOPS document.
- `realms` (SPEC Phase 2 note, DEPLOYMENT.md 8): realm files with the environment's URLs;
  production never gets `test-realm` (the only realm with a direct-grant client).
- `prometheus` (DEPLOYMENT.md 13, T-D-20): the environment's domain and scrape targets.
"""

import json
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import render_config
from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]

SOPS_DOCUMENT = {
    "common": {"WEBHOOK_SECRET_ENCRYPTION_KEY": "k1", "PUBLIC_NOTE": "shared"},
    "api": {"DATABASE_URL": "postgresql+asyncpg://app_api:pw@db/appointments"},
    "worker": {"DATABASE_URL": "postgresql+asyncpg://app_jobs:pw@db/appointments"},
    "migrate": {"DATABASE_URL": "postgresql+asyncpg://app_owner:pw@db/appointments"},
    "keycloak": {"KC_DB_PASSWORD": "it's a secret"},
    "ops": {"SALT": "s"},
    "sops": {"mac": "ENC[...]"},
}


# --- env ------------------------------------------------------------------------------


def test_P10_env_files_merge_common_into_each_role(tmp_path: Path) -> None:
    render_config.render_env(SOPS_DOCUMENT, tmp_path)
    files = sorted(p.name for p in tmp_path.iterdir())
    assert files == ["api.env", "keycloak.env", "migrate.env", "ops.env", "worker.env"]
    api = render_config.read_env(tmp_path / "api.env")
    assert api == {
        "WEBHOOK_SECRET_ENCRYPTION_KEY": "k1",
        "PUBLIC_NOTE": "shared",
        "DATABASE_URL": "postgresql+asyncpg://app_api:pw@db/appointments",
    }
    assert render_config.read_env(tmp_path / "worker.env")["DATABASE_URL"].startswith(
        "postgresql+asyncpg://app_jobs"
    )


def test_P10_each_role_gets_only_its_own_secrets(tmp_path: Path) -> None:
    render_config.render_env(SOPS_DOCUMENT, tmp_path)
    assert "KC_DB_PASSWORD" not in render_config.read_env(tmp_path / "api.env")
    assert "SALT" not in render_config.read_env(tmp_path / "worker.env")


def test_P10_env_files_are_private_and_quote_safely(tmp_path: Path) -> None:
    render_config.render_env(SOPS_DOCUMENT, tmp_path)
    path = tmp_path / "keycloak.env"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert render_config.read_env(path)["KC_DB_PASSWORD"] == "it's a secret"


@pytest.mark.parametrize("value", ["two\nlines", "back\\slash'and\"quotes"])
def test_P10_env_values_that_compose_cannot_read_back_are_refused(
    tmp_path: Path, value: str
) -> None:
    with pytest.raises(ValueError, match="KEY"):
        render_config.render_env({"api": {"KEY": value}}, tmp_path)


def test_P10_env_keys_must_be_variable_names(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="not a variable name"):
        render_config.render_env({"api": {"bad key": "x"}}, tmp_path)


# --- realms ---------------------------------------------------------------------------


def _realms(tmp_path: Path, env: str) -> dict[str, dict[str, Any]]:
    render_config.render_realms(env, "staging.example.eu", tmp_path)
    return {p.name: json.loads(p.read_text()) for p in sorted(tmp_path.glob("*.json"))}


def _uris(realm: dict[str, Any]) -> list[str]:
    return [
        uri
        for client in realm.get("clients", [])
        for uri in (*client.get("redirectUris", []), *client.get("webOrigins", []))
    ]


def test_P10_staging_realms_use_the_environment_urls(tmp_path: Path) -> None:
    realms = _realms(tmp_path, "staging")
    assert set(realms) == {"platform-realm.json", "customers-realm.json", "test-realm.json"}
    platform = _uris(realms["platform-realm.json"])
    assert "https://api.staging.example.eu/docs/oauth2-redirect" in platform
    assert "https://langfuse.staging.example.eu/api/auth/callback/keycloak" in platform
    for realm in realms.values():
        assert all(uri.startswith("https://") for uri in _uris(realm))
        assert "localhost" not in json.dumps(realm)


def test_P10_production_realms_exclude_the_test_realm(tmp_path: Path) -> None:
    assert set(_realms(tmp_path, "production")) == {
        "platform-realm.json",
        "customers-realm.json",
    }


def test_P10_git_realm_files_stay_local(tmp_path: Path) -> None:
    before = (ROOT / "deploy/keycloak/platform-realm.json").read_text()
    _realms(tmp_path, "staging")
    assert (ROOT / "deploy/keycloak/platform-realm.json").read_text() == before
    assert "http://localhost:8000" in before  # dev and T-P2-43 import them as they are


def test_P10_unknown_environment_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="local"):
        render_config.render_realms("local", "x", tmp_path)


# --- prometheus -----------------------------------------------------------------------


def _targets(config: dict[str, Any]) -> dict[str, list[str]]:
    return {
        job["job_name"]: [t for sc in job["static_configs"] for t in sc["targets"]]
        for job in config["scrape_configs"]
    }


def test_T_D_20_production_probes_use_the_domain(tmp_path: Path) -> None:
    out = tmp_path / "prometheus.yml"
    render_config.render_prometheus("production", "appointments.eu", out)
    targets = _targets(yaml.safe_load(out.read_text()))
    assert targets["probe_api_ready"] == ["https://api.appointments.eu/ready"]
    assert targets["probe_auth_discovery"] == [
        "https://auth.appointments.eu/realms/customers/.well-known/openid-configuration"
    ]
    assert targets["probe_certificates"] == ["api.appointments.eu:443", "auth.appointments.eu:443"]
    assert targets["api"] == ["app-vm-1:8000", "app-vm-2:8000"]
    assert "example.eu" not in out.read_text()


def test_T_D_20_staging_scrapes_the_staging_containers(tmp_path: Path) -> None:
    out = tmp_path / "prometheus.yml"
    render_config.render_prometheus("staging", "staging.example.eu", out)
    targets = _targets(yaml.safe_load(out.read_text()))
    assert targets["api"] == ["api-1:8000", "api-2:8000"]
    assert targets["worker"] == ["worker-1:9100", "worker-2:9100"]
    assert targets["keycloak"] == ["keycloak-1:9000", "keycloak-2:9000"]
    assert targets["node"] == ["node-exporter:9101"]
    assert targets["probe_keycloak_ready"] == [
        "http://keycloak-1:9000/health/ready",
        "http://keycloak-2:9000/health/ready",
    ]
    assert targets["probe_api_ready"] == ["https://api.staging.example.eu/ready"]


@requires_docker
@pytest.mark.docker
def test_P10_docker_compose_reads_rendered_values_verbatim(tmp_path: Path) -> None:
    tricky = {
        "DOLLAR": "pa$$word${HOME}",
        "QUOTE": "it's",
        "HASH": "a #not-a-comment",
        "SPACES": "  padded  ",
        "URL": "postgresql+asyncpg://u:p%40ss@db:5432/a?ssl=verify-full",
    }
    render_config.render_env({"api": tricky}, tmp_path)
    compose = tmp_path / "compose.yml"
    compose.write_text("services:\n  probe:\n    image: busybox\n    env_file: [api.env]\n")
    out = json.loads(
        docker("compose", "--file", str(compose), "config", "--format", "json", timeout=60)
    )
    environment = out["services"]["probe"]["environment"]
    # `config` prints `$` as `$$` so its output can be parsed again: read literally.
    assert {k: v.replace("$$", "$") for k, v in environment.items()} == tricky
