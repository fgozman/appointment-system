"""T-D-05 against a real uvicorn process, configured like the api container."""

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
DRAIN_SECONDS = 2.0


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


def _wait_ready(base: str, timeout: float = 30) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if httpx.get(f"{base}/ready", timeout=1).status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(0.2)
    raise AssertionError("server did not become ready")


def _poll_until_not_ready(base: str, within: float) -> httpx.Response:
    deadline = time.monotonic() + within
    while True:
        response = httpx.get(f"{base}/ready", timeout=2)
        if response.status_code != 200 or time.monotonic() > deadline:
            return response
        time.sleep(0.05)


@pytest.fixture
def api_process(
    database_url: str, request: pytest.FixtureRequest
) -> Iterator[tuple[subprocess.Popen[bytes], str]]:
    port = _free_port()
    workers = str(request.param)
    env = {**os.environ, "DATABASE_URL": database_url, "SHUTDOWN_DRAIN_SECONDS": str(DRAIN_SECONDS)}
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "--factory",
            "appointments.main:create_app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--workers",
            workers,
            "--timeout-graceful-shutdown",
            "30",
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield process, f"http://127.0.0.1:{port}"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@pytest.mark.parametrize(
    "api_process",
    [1, pytest.param(2, marks=pytest.mark.slow)],
    indirect=True,
    ids=["1-worker", "2-workers"],
)
def test_T_D_05_ready_503_during_drain_after_sigterm_then_exit(
    api_process: tuple[subprocess.Popen[bytes], str],
) -> None:
    process, base = api_process
    _wait_ready(base)

    process.send_signal(signal.SIGTERM)
    sigterm_at = time.monotonic()
    ready = _poll_until_not_ready(base, within=1.5)
    assert ready.status_code == 503
    assert ready.json() == {"status": "not_ready", "reason": "draining"}
    assert httpx.get(f"{base}/health", timeout=2).status_code == 200

    process.wait(timeout=DRAIN_SECONDS + 15)
    assert time.monotonic() - sigterm_at >= DRAIN_SECONDS - 0.1
    assert process.returncode in (0, -signal.SIGTERM)
