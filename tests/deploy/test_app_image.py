"""T-D-01: the application image (DEPLOYMENT.md 5.1)."""

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.deploy.docker import docker, requires_docker

ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE = ROOT / "deploy" / "docker" / "app.Dockerfile"
TAG = "appointments:t-d-01"
UNREACHABLE_DB = "postgresql+asyncpg://nobody:nothing@127.0.0.1:1/none"
SECRET_NAME = re.compile(r"(SECRET|PASSWORD|TOKEN|API_KEY|PRIVATE)[A-Z_]*=", re.IGNORECASE)

pytestmark = [pytest.mark.docker, pytest.mark.slow, requires_docker]


@pytest.fixture(scope="module")
def image() -> dict[str, Any]:
    docker(
        "build",
        "--file",
        str(DOCKERFILE),
        "--tag",
        TAG,
        "--build-arg",
        "GIT_SHA=0123456789abcdef",
        "--build-arg",
        "BUILD_DATE=2025-01-01T00:00:00Z",
        str(ROOT),
        timeout=1800,
    )
    inspected: dict[str, Any] = json.loads(docker("image", "inspect", TAG))[0]
    return inspected


def test_T_D_01_base_images_pinned_by_digest() -> None:
    froms = [line for line in DOCKERFILE.read_text().splitlines() if line.startswith("FROM ")]
    args = DOCKERFILE.read_text()
    assert froms
    for line in froms:
        ref = line.split()[1]
        if ref.startswith("${"):
            name = ref.strip("${}")
            match = re.search(rf"^ARG {name}=(\S+)$", args, re.MULTILINE)
            assert match, f"{name} has no default"
            ref = match.group(1)
        if ref in {"build", "uv"}:
            continue
        assert re.search(r":[\w.-]+@sha256:[0-9a-f]{64}$", ref), f"not pinned: {ref}"
        assert ":latest" not in ref


def test_T_D_01_runs_as_non_root_uid_10001(image: dict[str, Any]) -> None:
    assert image["Config"]["User"].split(":")[0] == "10001"
    uid = docker("run", "--rm", "--read-only", "--entrypoint", "id", TAG, "-u").strip()
    assert uid == "10001"


def test_T_D_01_oci_labels(image: dict[str, Any]) -> None:
    labels = image["Config"]["Labels"]
    assert labels["org.opencontainers.image.revision"] == "0123456789abcdef"
    assert labels["org.opencontainers.image.created"] == "2025-01-01T00:00:00Z"
    assert labels["org.opencontainers.image.source"]


def test_T_D_01_healthcheck_calls_health(image: dict[str, Any]) -> None:
    assert "/health" in " ".join(image["Config"]["Healthcheck"]["Test"])


def test_T_D_01_serves_health_with_read_only_root_filesystem(image: dict[str, Any]) -> None:
    container = docker(
        "run",
        "--detach",
        "--read-only",
        "--tmpfs",
        "/tmp",  # noqa: S108 - container tmpfs mount, not a host temp file
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--env",
        f"DATABASE_URL={UNREACHABLE_DB}",
        "--publish",
        "127.0.0.1::8000",
        TAG,
    ).strip()
    try:
        port = docker("port", container, "8000/tcp").strip().splitlines()[0].rsplit(":", 1)[1]
        body = _wait_for_health(f"http://127.0.0.1:{port}/health", container)
        assert body == {"status": "ok"}
        logs = docker("logs", container)
        assert "Read-only file system" not in logs
        for line in filter(None, logs.splitlines()):
            json.loads(line)  # all output is JSON
    finally:
        docker("rm", "--force", container, check=False)


def test_T_D_01_no_secrets_or_env_files_in_layers(image: dict[str, Any]) -> None:
    history = docker("history", "--no-trunc", "--format", "{{.CreatedBy}}", TAG)
    assert ".env" not in history
    assert not SECRET_NAME.search(history), history
    env = image["Config"]["Env"]
    assert not [item for item in env if SECRET_NAME.search(item + "=")]
    found = docker(
        "run",
        "--rm",
        "--entrypoint",
        "find",
        TAG,
        "/app",
        "/opt/venv",
        "/root",
        "/home",
        "(",
        "-name",
        ".env",
        "-o",
        "-name",
        ".env.*",
        "-o",
        "-name",
        "*.sops.yaml",
        "-o",
        "-name",
        "id_rsa*",
        "-o",
        "-name",
        "*.key",
        "-o",
        "-path",
        "*/tests/fakes*",
        "-o",
        "-name",
        ".git",
        ")",
        "-print",
        check=False,
    )
    assert found.strip() == ""
    app_files = set(docker("run", "--rm", "--entrypoint", "ls", TAG, "-A", "/app").split())
    assert app_files == {"alembic", "alembic.ini"}


def _wait_for_health(url: str, container: str, timeout: float = 60) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=2)
            if response.status_code == 200:
                return response.json()
        except httpx.TransportError:
            pass
        time.sleep(0.5)
    raise AssertionError(f"no /health:\n{docker('logs', container, check=False)}")


def test_T_D_01_api_runs_one_process_per_container(image: dict[str, Any]) -> None:
    """DEPLOYMENT.md 3.2: one uvicorn process per API container (scale by containers), so
    one `/metrics` scrape sees every request of the container (T-D-15 alerts)."""
    command = image["Config"]["Cmd"]
    assert command[0] == "uvicorn"
    assert "--workers" not in command or command[command.index("--workers") + 1] == "1"
    container = docker(
        "run", "--detach", "--read-only", "--tmpfs", "/tmp",  # noqa: S108 - container tmpfs
        "--env", f"DATABASE_URL={UNREACHABLE_DB}", "--publish", "127.0.0.1::8000", TAG,
    ).strip()  # fmt: skip
    try:
        port = docker("port", container, "8000/tcp").strip().splitlines()[0].rsplit(":", 1)[1]
        base = f"http://127.0.0.1:{port}"
        _wait_for_health(f"{base}/health", container)
        for _ in range(20):
            httpx.get(f"{base}/health", timeout=2)
        for _ in range(3):  # every scrape sees all of them, not one process's share
            body = httpx.get(f"{base}/metrics", timeout=2).text
            counted = re.search(
                r'^appointments_http_requests_total\{method="GET",route="/health",'
                r'status="200"\} (\S+)$',
                body,
                re.MULTILINE,
            )
            assert counted, body
            assert float(counted.group(1)) >= 21
    finally:
        docker("rm", "--force", container, check=False)
