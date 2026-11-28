"""T-P9-01 (unit): Langfuse exporter setup, cost table, usage outside a node span."""

import base64
from decimal import Decimal
from typing import Any

import pytest
from opentelemetry.exporter.otlp.proto.http import trace_exporter as otlp
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel

from appointments.adapters.chat_models import LangChainChatModel
from appointments.config import Settings
from appointments.observability.tracing import (
    build_tracer_provider,
    call_cost,
    node_span,
    record_model_call,
)

DB = "postgresql+asyncpg://nobody@localhost/none"


def test_T_P9_01_no_langfuse_settings_no_exporter() -> None:
    assert build_tracer_provider(Settings(database_url=DB), "appointments-api") is None
    partial = Settings(database_url=DB, langfuse_host="http://langfuse:3000")
    assert build_tracer_provider(partial, "appointments-api") is None


def test_T_P9_01_langfuse_exporter_uses_otlp_endpoint_and_basic_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[dict[str, Any]] = []

    class Recording(InMemorySpanExporter):
        def __init__(self, **kwargs: Any) -> None:
            super().__init__()
            created.append(kwargs)

    monkeypatch.setattr(otlp, "OTLPSpanExporter", Recording)
    settings = Settings(
        database_url=DB,
        app_env="staging",
        langfuse_host="http://langfuse:3000/",
        langfuse_public_key="pk-lf-x",
        langfuse_secret_key="sk-lf-y",
    )
    provider = build_tracer_provider(settings, "appointments-api")
    assert provider is not None
    try:
        (kwargs,) = created
        assert kwargs["endpoint"] == "http://langfuse:3000/api/public/otel/v1/traces"
        expected = "Basic " + base64.b64encode(b"pk-lf-x:sk-lf-y").decode()
        assert kwargs["headers"] == {"Authorization": expected}
        assert provider.resource.attributes["service.name"] == "appointments-api"
        assert provider.resource.attributes["deployment.environment"] == "staging"
    finally:
        provider.shutdown()


def test_T_P9_01_cost_from_price_table() -> None:
    assert call_cost("claude-sonnet-5-5", 1_000_000, 1_000_000) == Decimal("18")
    assert call_cost("not-priced", 1, 1) is None


def test_T_P9_01_model_calls_outside_a_node_are_not_traced() -> None:
    record_model_call("anthropic", "claude-haiku-5-5", 1, 1)  # no error, nothing recorded


class _Answer(BaseModel):
    value: int


class _Raw:
    usage_metadata = {"input_tokens": 70, "output_tokens": 7}  # noqa: RUF012


class _Scripted:
    model = "scripted-model"

    def with_structured_output(self, schema: Any, include_raw: bool) -> "_Scripted":
        return self

    async def ainvoke(self, messages: Any) -> dict[str, Any]:
        return {"raw": _Raw(), "parsed": {"value": 1}, "parsing_error": None}


async def test_T_P9_01_langchain_adapter_reports_provider_model_and_tokens() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    labelled = LangChainChatModel([_Scripted()], [("anthropic", "claude-haiku-5-5")])  # type: ignore[list-item]
    unlabelled = LangChainChatModel([_Scripted()])  # type: ignore[list-item]
    with node_span(provider.get_tracer("t"), "classify"):
        await labelled.structured(_Answer, "s", "u")
        await unlabelled.structured(_Answer, "s", "u")
    (span,) = exporter.get_finished_spans()
    attributes = dict(span.attributes or {})
    assert attributes["gen_ai.system"] == "anthropic,unknown"
    assert attributes["gen_ai.request.model"] == "claude-haiku-5-5,scripted-model"
    assert attributes["gen_ai.usage.input_tokens"] == 140
    assert "gen_ai.usage.cost" not in attributes  # scripted-model has no price
