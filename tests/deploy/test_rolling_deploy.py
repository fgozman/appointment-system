"""T-D-12: a rolling deploy under load (smoke traffic running) has no failed bookings and
fewer than 0.1% failed requests (DEPLOYMENT.md 10, 12, 15).

`scripts/deploy.sh roll` recreates api-1, api-2, worker-1, worker-2, keycloak-1 and
keycloak-2 one at a time, waiting for each to be healthy (and, for api, back in the edge's
pool) before the next. Meanwhile one booking stream (hold, book, cancel) and readers
(services, availability) go through the edge. Draining (/ready 503 for 10 s after SIGTERM)
takes a container out of the pool before it stops.
"""

import os
import subprocess
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from scripts.smoke_test import Config, Edge, Smoke
from tests.deploy.docker import requires_docker
from tests.deploy.stack import HTTPS_PORT, PROJECT, ROOT, STAGING
from tests.deploy.staging import StagingTarget

pytestmark = [pytest.mark.staging, pytest.mark.docker, pytest.mark.slow, requires_docker]

ROLLED = ("api-1", "api-2", "worker-1", "worker-2", "keycloak-1", "keycloak-2")
READERS = 4
# Paced below the per-key limit (600/min per API process) even while one process serves.
READ_PAUSE = 1.0
BOOK_PAUSE = 1.0


@dataclass
class Tally:
    requests: Counter[str] = field(default_factory=Counter)
    bookings: Counter[str] = field(default_factory=Counter)
    errors: list[str] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record(self, kind: str, ok: bool, detail: str = "", requests: int = 1) -> None:
        with self.lock:
            self.requests["ok" if ok else "failed"] += requests
            if kind == "booking":
                self.bookings["ok" if ok else "failed"] += 1
            if not ok and len(self.errors) < 20:
                self.errors.append(f"{kind}: {detail}")


def _smoke(staging: StagingTarget) -> Smoke:
    if staging.local is None:
        config = Config.from_env(staging.smoke_env)
    else:
        assert staging.local.root_ca is not None
        config = Config(
            api_url=staging.api_url,
            auth_url=staging.auth_url,
            api_key=staging.smoke_env["SMOKE_API_KEY"],
            readonly_database_url="",
            connect=f"127.0.0.1:{HTTPS_PORT}",
            ca_file=str(staging.local.root_ca),
        )
    smoke = Smoke(config, Edge(config))
    smoke.catalogue()
    return smoke


def _booker(smoke: Smoke, tally: Tally, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            booking = smoke.book()
            smoke.cancel(booking)
            tally.record("booking", True, requests=4)  # availability, hold, book, cancel
        except Exception as error:  # every failure counts
            tally.record("booking", False, f"{type(error).__name__}: {error}")
        stop.wait(BOOK_PAUSE)


def _reader(smoke: Smoke, tally: Tally, stop: threading.Event) -> None:
    # Client traffic only: /ready is the edge's probe, and a draining container answers it
    # 503 on purpose until the edge stops routing to it.
    paths = ["/v1/services", f"/v1/resources/{smoke.resource_id}/schedule-blocks"]
    i = 0
    while not stop.is_set():
        path = paths[i % len(paths)]
        i += 1
        try:
            response = smoke.api("GET", path)
            tally.record("read", response.status_code == 200, f"{path} {response.status_code}")
        except httpx.HTTPError as error:
            tally.record("read", False, f"{path} {type(error).__name__}")
        stop.wait(READ_PAUSE)


def _roll(staging: StagingTarget) -> None:
    env = os.environ.copy()
    if staging.local is not None:
        env |= staging.local.env | {
            "COMPOSE_CMD": f"docker compose --project-name {PROJECT} --file {STAGING}",
        }
    result = subprocess.run(
        [str(ROOT / "scripts" / "deploy.sh"), "roll", *ROLLED],
        env=env, check=False, timeout=1800, capture_output=True, text=True,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr[-3000:]


def test_T_D_12_rolling_deploy_under_load(staging: StagingTarget) -> None:
    smoke = _smoke(staging)
    tally = Tally()
    stop = threading.Event()
    threads = [threading.Thread(target=_booker, args=(smoke, tally, stop))]
    threads += [
        threading.Thread(target=_reader, args=(_smoke(staging), tally, stop))
        for _ in range(READERS)
    ]
    for thread in threads:
        thread.start()
    try:
        time.sleep(5)  # traffic flows before the deploy starts
        _roll(staging)
        time.sleep(5)
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=60)
    total = tally.requests["ok"] + tally.requests["failed"]
    assert tally.bookings["ok"] >= 5, tally  # bookings really ran during the roll
    assert tally.bookings["failed"] == 0, tally.errors
    assert total > 500, total
    assert tally.requests["failed"] / total < 0.001, (tally.requests, tally.errors)


def test_T_D_12_deploy_script_is_strict_shell() -> None:
    script = (ROOT / "scripts" / "deploy.sh").read_text()
    assert script.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in script
    assert Path(ROOT / "scripts" / "deploy.sh").stat().st_mode & 0o111
