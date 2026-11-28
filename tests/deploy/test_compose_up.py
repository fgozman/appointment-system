"""T-P10-04: the Docker images build; `docker compose up` runs migrations and passes the
health checks (compose.staging.yml, the same images and order as staging and production:
migrate → db-roles → api/worker; keycloak → keycloak-config)."""

import pytest

from appointments.db.migrations import expected_heads
from tests.deploy.docker import requires_docker
from tests.deploy.stack import IMAGES, LocalStack, edge_url

pytestmark = [pytest.mark.docker, pytest.mark.slow, requires_docker]

ONE_SHOTS = {"migrate", "db-roles", "keycloak-config"}
LONG_RUNNING = {
    "postgres", "api-1", "api-2", "worker-1", "worker-2", "keycloak-1", "keycloak-2", "caddy",
}  # fmt: skip


def test_T_P10_04_every_image_builds(local_stack: LocalStack) -> None:
    for variable, (tag, _) in IMAGES.items():
        assert local_stack.env[variable] == tag


def test_T_P10_04_one_shots_ran_and_succeeded(local_stack: LocalStack) -> None:
    states = {s["Service"]: s for s in local_stack.services()}
    for name in ONE_SHOTS:
        assert states[name]["State"] == "exited", name
        assert states[name]["ExitCode"] == 0, name


def test_T_P10_04_migrations_are_at_head(local_stack: LocalStack) -> None:
    version = local_stack.psql("SELECT version_num FROM alembic_version")
    assert set(version.split()) == set(expected_heads())


def test_T_P10_04_role_logins_were_provisioned(local_stack: LocalStack) -> None:
    rows = local_stack.psql(
        "SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname LIKE 'app\\_%' ORDER BY 1"
    )
    assert rows.splitlines() == [
        "app_api|t", "app_jobs|t", "app_owner|t", "app_platform|t", "app_readonly|t",
    ]  # fmt: skip
    settings = local_stack.psql(
        "SELECT unnest(setconfig) FROM pg_db_role_setting s JOIN pg_roles r "
        "ON r.oid = s.setrole WHERE r.rolname = 'app_api' ORDER BY 1"
    )
    assert settings.splitlines() == [
        "idle_in_transaction_session_timeout=60s", "statement_timeout=30s",
    ]  # fmt: skip


def test_T_P10_04_long_running_services_are_healthy(local_stack: LocalStack) -> None:
    states = {s["Service"]: s for s in local_stack.services()}
    assert set(states) >= LONG_RUNNING
    for name in LONG_RUNNING:
        assert states[name]["State"] == "running", name
        assert states[name]["Health"] == "healthy", name


def test_T_P10_04_api_is_ready_through_the_edge(local_stack: LocalStack) -> None:
    url, kwargs = edge_url("api", "/ready")
    with local_stack.client() as client:
        response = client.get(url, **kwargs)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
