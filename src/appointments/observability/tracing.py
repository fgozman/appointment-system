"""Conversation traces for Langfuse through OpenTelemetry (SPEC 13, DEPLOYMENT.md 9).

One trace per client turn (`conversation_turn`) with one child span per graph node. A node
that called models is a Langfuse *generation*: model names, summed tokens and the cost from
`model_prices.json`. Spans carry ids and numbers only, never message text or contacts.
Without `LANGFUSE_*` settings nothing is exported (a no-op tracer).
"""

import base64
import json
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache
from importlib import resources
from typing import TYPE_CHECKING

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

if TYPE_CHECKING:
    from appointments.config import Settings

TRACER_NAME = "appointments.conversation"
TURN_SPAN = "conversation_turn"
PER_MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class Price:
    """USD per million tokens."""

    input: Decimal
    output: Decimal


@cache
def model_prices() -> dict[str, Price]:
    raw = json.loads(
        resources.files("appointments.observability").joinpath("model_prices.json").read_text()
    )
    return {
        model: Price(Decimal(str(p["input"])), Decimal(str(p["output"])))
        for model, p in raw["models"].items()
    }


def call_cost(model: str, input_tokens: int, output_tokens: int) -> Decimal | None:
    price = model_prices().get(model)
    if price is None:
        return None
    return (input_tokens * price.input + output_tokens * price.output) / PER_MILLION


@dataclass
class NodeUsage:
    """Model calls made while one graph node ran."""

    providers: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal | None = Decimal(0)

    def add(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
        if provider not in self.providers:
            self.providers.append(provider)
        if model not in self.models:
            self.models.append(model)
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        price = call_cost(model, input_tokens, output_tokens)
        # One unpriced model makes the node's cost unknown rather than too low.
        self.cost = None if price is None or self.cost is None else self.cost + price


_node_usage: ContextVar[NodeUsage | None] = ContextVar("node_usage", default=None)


def record_model_call(provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
    """Adds a model call to the running node's span; outside a node it is not traced."""
    usage = _node_usage.get()
    if usage is not None:
        usage.add(provider, model, input_tokens, output_tokens)


@contextmanager
def node_span(tracer: trace.Tracer, name: str) -> Iterator[None]:
    usage = NodeUsage()
    token = _node_usage.set(usage)
    try:
        with tracer.start_as_current_span(name) as span:
            try:
                yield
            finally:
                _describe(span, usage)
    finally:
        _node_usage.reset(token)


def _describe(span: trace.Span, usage: NodeUsage) -> None:
    if not usage.calls:
        span.set_attribute("langfuse.observation.type", "span")
        return
    span.set_attributes(
        {
            "langfuse.observation.type": "generation",
            "gen_ai.system": ",".join(usage.providers),
            "gen_ai.request.model": ",".join(usage.models),
            "langfuse.observation.model.name": usage.models[-1],
            "gen_ai.usage.input_tokens": usage.input_tokens,
            "gen_ai.usage.output_tokens": usage.output_tokens,
            "appointments.model_calls": usage.calls,
        }
    )
    if usage.cost is not None:
        span.set_attribute("gen_ai.usage.cost", float(usage.cost))


@contextmanager
def turn_span(
    tracer: trace.Tracer, company_id: str, session_id: str, channel: str, language: str | None
) -> Iterator[None]:
    """The root span of one client turn; the session groups turns in Langfuse."""
    attributes = {
        "langfuse.trace.name": TURN_SPAN,
        "langfuse.session.id": session_id,
        "appointments.company_id": company_id,
        "appointments.session_id": session_id,
        "appointments.channel": channel,
    }
    if language:
        attributes["appointments.language"] = language
    with tracer.start_as_current_span(TURN_SPAN, attributes=attributes):
        yield


NO_OP_TRACER: trace.Tracer = trace.NoOpTracer()


def build_tracer_provider(settings: "Settings", service: str) -> TracerProvider | None:
    """OTLP/HTTP to Langfuse (`<host>/api/public/otel`) when all three settings are set."""
    if not (
        settings.langfuse_host and settings.langfuse_public_key and settings.langfuse_secret_key
    ):
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

    credentials = f"{settings.langfuse_public_key}:{settings.langfuse_secret_key}".encode()
    exporter = OTLPSpanExporter(
        endpoint=f"{settings.langfuse_host.rstrip('/')}/api/public/otel/v1/traces",
        headers={"Authorization": "Basic " + base64.b64encode(credentials).decode()},
    )
    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": service, "deployment.environment": settings.app_env}
        )
    )
    provider.add_span_processor(BatchSpanProcessor(exporter))
    return provider
