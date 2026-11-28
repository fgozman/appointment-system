"""T-D-18 (local stack, DEPLOYMENT.md 19.2 Phase 9): a conversation turn produces a Langfuse
trace with one span per graph node. Starts the `langfuse` profile of compose.dev.yml under
its own project name and port, sends a turn through the API with the real OTLP exporter,
and reads the trace back from Langfuse's public API."""

import base64
import json
import os
import socket
import time
import urllib.error
import urllib.request
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider

from appointments.config import Settings
from appointments.container import AppOverrides
from appointments.observability.tracing import build_tracer_provider
from tests.api.booking import Desk, desk
from tests.api.conftest import (
    _api,
    app_overrides,
    auth_settings,
    chat_models,
    clock,
    database,
    email,
    http_mock,
    idp,
    jwks,
    messaging,
    tenant_a,
    tokens,
    waitlist,
)
from tests.api.conversation import CARDIO, Chat, understood
from tests.deploy.docker import docker, requires_docker
from tests.fakes.chat_model import FakeChatModelFactory

# API-test fixtures this deployment test runs on (tests/api/conftest.py).
__all__ = [
    "app_overrides",
    "auth_settings",
    "chat_models",
    "clock",
    "database",
    "desk",
    "email",
    "http_mock",
    "idp",
    "jwks",
    "messaging",
    "tenant_a",
    "tokens",
    "waitlist",
]

pytestmark = [pytest.mark.docker, pytest.mark.slow, requires_docker]

ROOT = Path(__file__).resolve().parents[2]
PROJECT = "appointments-t-d-18"
PUBLIC_KEY, SECRET_KEY = "pk-lf-local", "sk-lf-local"  # local-only keys of compose.dev.yml
TURN_NODES = ["detect_language", "understand_message", "resolve_and_match", "booking_actions"]


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port: int = probe.getsockname()[1]
        return port


@pytest.fixture(scope="module")
def langfuse_url() -> Iterator[str]:
    """`T_D_18_LANGFUSE_URL` reuses a running local stack instead of starting one."""
    running = os.environ.get("T_D_18_LANGFUSE_URL")
    if running:
        _warm_up(running)
        yield running
        return
    port = _free_port()
    compose = ["compose", "--project-name", PROJECT, "--file", str(ROOT / "docker-compose.yml")]
    env = {"LANGFUSE_PORT": str(port)}
    services = ["langfuse-web", "langfuse-worker"]
    try:
        docker(*compose, "--profile", "langfuse", "up", "-d", "--wait", *services, env=env)
        url = f"http://127.0.0.1:{port}"
        _warm_up(url)
        yield url
    finally:
        docker(*compose, "--profile", "langfuse", "down", "-v", check=False, env=env)


def _get(url: str) -> Any:
    credentials = base64.b64encode(f"{PUBLIC_KEY}:{SECRET_KEY}".encode()).decode()
    request = urllib.request.Request(url, headers={"Authorization": f"Basic {credentials}"})  # noqa: S310 - local URL
    with urllib.request.urlopen(request, timeout=10) as response:  # noqa: S310
        return json.loads(response.read())


def _poll(check: Any, timeout: float = 180) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        try:
            found = check()
        except urllib.error.URLError:
            found = None
        if found:
            return found
        if time.monotonic() > deadline:
            raise AssertionError("Langfuse did not show the trace in time")
        time.sleep(2)


def _provider(url: str) -> TracerProvider:
    settings = Settings(
        database_url="postgresql+asyncpg://unused@localhost/none",
        langfuse_host=url,
        langfuse_public_key=PUBLIC_KEY,
        langfuse_secret_key=SECRET_KEY,
    )
    built = build_tracer_provider(settings, "appointments-api")
    assert built is not None
    return built


def _warm_up(url: str) -> None:
    """Healthy is not ready: Langfuse may still migrate and answers 500 meanwhile (the
    exporter does not retry that). Send probe spans until one is readable."""

    def visible() -> bool:
        probe = _provider(url)
        with probe.get_tracer("warm-up").start_as_current_span("warm-up"):
            pass
        probe.shutdown()
        time.sleep(3)
        return bool(_get(f"{url}/api/public/traces?name=warm-up")["data"])

    _poll(visible, timeout=300)


@pytest.fixture
def provider(langfuse_url: str) -> Iterator[TracerProvider]:
    built = _provider(langfuse_url)
    yield built
    built.shutdown()


@pytest.fixture
async def chat(
    auth_settings: Settings,
    app_overrides: AppOverrides,
    jwks: Any,
    provider: TracerProvider,
    desk: Desk,
    chat_models: FakeChatModelFactory,
) -> AsyncIterator[Chat]:
    """The conversation API with the real OTLP exporter to the local Langfuse."""
    traced = AppOverrides(**(vars(app_overrides) | {"tracer_provider": provider}))
    await desk.set_service(name=CARDIO)
    key = await desk.tenant.api_key(("conversation",))
    async with _api(auth_settings, traced) as api:
        yield Chat(api, desk, chat_models, key)


async def test_T_D_18_conversation_turn_is_a_langfuse_trace_with_a_span_per_node(
    chat: Chat, provider: TracerProvider, langfuse_url: str
) -> None:
    await chat.start(language="en")
    chat.models.for_node_model("understand_message").reports(
        "anthropic", "claude-haiku-5-5", input_tokens=1200, output_tokens=300
    )
    await chat.say("cardiology tomorrow", understood(service_text="cardiology"))
    assert provider.force_flush(30_000)

    def turn_trace() -> dict[str, Any] | None:
        traces = _get(f"{langfuse_url}/api/public/traces?sessionId={chat.session_id}")["data"]
        for trace in traces:
            observations = _get(f"{langfuse_url}/api/public/observations?traceId={trace['id']}")
            names = [o["name"] for o in observations["data"]]
            if "understand_message" in names and "write_reply" in names:
                return {"trace": trace, "observations": observations["data"]}
        return None

    found = _poll(turn_trace)
    names = [o["name"] for o in found["observations"]]
    for node in [*TURN_NODES, "write_reply"]:
        assert names.count(node) == 1, names
    assert found["trace"]["name"] == "conversation_turn"
    (understanding,) = [o for o in found["observations"] if o["name"] == "understand_message"]
    assert understanding["type"] == "GENERATION"
    assert understanding["model"] == "claude-haiku-5-5"
    usage = understanding.get("usageDetails") or understanding.get("usage") or {}
    assert usage.get("input") == 1200, understanding
    assert "cardiology tomorrow" not in json.dumps(found)  # no message text in traces
