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


def _config(path: Path) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(
        docker("compose", "--file", str(path), "config", "--format", "json", timeout=60)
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
