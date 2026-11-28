"""T-D-17: both Keycloak nodes report the cluster health check `UP` (and see each other);
stopping one node keeps logins working (DEPLOYMENT.md 8: two nodes, jdbc-ping)."""

import json
import re
import time

import httpx
import pytest

from tests.deploy.docker import requires_docker
from tests.deploy.stack import TEST_PASSWORD, TEST_USER
from tests.deploy.staging import StagingTarget

pytestmark = [pytest.mark.staging, pytest.mark.docker, pytest.mark.slow, requires_docker]

NODES = ("keycloak-1", "keycloak-2")


def _management(staging: StagingTarget, node: str, path: str) -> str:
    """GET on the node's private management port (9000), from inside the container."""
    script = (
        "exec 3<>/dev/tcp/127.0.0.1/9000 && "
        f"printf 'GET {path} HTTP/1.1\\r\\nHost: localhost\\r\\nConnection: close\\r\\n\\r\\n' >&3"
        " && cat <&3"
    )
    return staging.compose("exec", "-T", node, "bash", "-c", script)


def _ready(staging: StagingTarget, node: str) -> dict[str, str]:
    body = _management(staging, node, "/health/ready")
    document = json.loads(body[body.index("{") :])
    return {check["name"]: check["status"] for check in document["checks"]} | {
        "overall": document["status"]
    }


def _cluster_size(staging: StagingTarget, node: str) -> int:
    match = re.search(
        r"^vendor_cluster_size\{[^}]*\} ([\d.]+)$", _management(staging, node, "/metrics"), re.M
    )
    return int(float(match.group(1))) if match else 0


def _login(staging: StagingTarget) -> int:
    url, extra = staging.url("auth", "/realms/test/protocol/openid-connect/token")
    with httpx.Client(verify=staging.verify(), timeout=30) as client:
        response = client.post(
            url,
            headers=extra.get("headers", {}),
            extensions=extra.get("extensions"),
            data={
                "grant_type": "password",
                "client_id": "test-client",
                "username": TEST_USER,
                "password": TEST_PASSWORD,
            },
        )
    return response.status_code


def _wait(condition: object, seconds: float = 240) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if condition():  # type: ignore[operator]
                return
        except (AssertionError, ValueError, KeyError):
            pass
        time.sleep(3)
    raise AssertionError("condition not met in time")


def test_T_D_17_both_nodes_report_the_cluster_health_check_up(staging: StagingTarget) -> None:
    for node in NODES:
        checks = _ready(staging, node)
        assert checks["overall"] == "UP", node
        assert checks["Keycloak cluster health check"] == "UP", node
        assert _cluster_size(staging, node) == 2, node


def test_T_D_17_logins_keep_working_with_one_node_stopped(staging: StagingTarget) -> None:
    assert _login(staging) == 200
    staging.compose("stop", "keycloak-1", timeout=120)
    try:
        _wait(lambda: _cluster_size(staging, "keycloak-2") == 1)
        assert [_login(staging) for _ in range(10)] == [200] * 10  # both upstreams tried
    finally:
        staging.compose("start", "keycloak-1", timeout=120)
    _wait(lambda: _ready(staging, "keycloak-1")["overall"] == "UP")
    _wait(lambda: _cluster_size(staging, "keycloak-1") == 2 == _cluster_size(staging, "keycloak-2"))
    assert _login(staging) == 200
