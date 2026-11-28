"""T-P9-01: one trace span per graph node with model, tokens and cost (SPEC 13, 12.1),
recorded with an in-memory exporter. Spans carry metadata only: never message text."""

from decimal import Decimal

import pytest
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from appointments.container import AppOverrides
from tests.api.booking import PHONE, Desk, desk
from tests.api.conversation import Chat, chat, understood

__all__ = ["chat", "desk"]

TEXT = "cardiology tomorrow morning"


@pytest.fixture
def exporter() -> InMemorySpanExporter:
    return InMemorySpanExporter()


@pytest.fixture
def app_overrides(app_overrides: AppOverrides, exporter: InMemorySpanExporter) -> AppOverrides:
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return AppOverrides(**(vars(app_overrides) | {"tracer_provider": provider}))


def _by_name(spans: tuple[ReadableSpan, ...]) -> dict[str, list[ReadableSpan]]:
    named: dict[str, list[ReadableSpan]] = {}
    for span in spans:
        named.setdefault(span.name, []).append(span)
    return named


async def test_T_P9_01_one_span_per_graph_node_under_one_turn_trace(
    chat: Chat, desk: Desk, exporter: InMemorySpanExporter
) -> None:
    await chat.start(language="en")
    exporter.clear()
    chat.models.for_node_model("understand_message").reports(
        "anthropic", "claude-haiku-5-5", input_tokens=1200, output_tokens=300
    )
    await chat.say(TEXT, understood(service_text="cardiology", date_phrase="tomorrow"))

    spans = _by_name(exporter.get_finished_spans())
    nodes = ["detect_language", "understand_message", "resolve_and_match", "booking_actions"]
    for node in [*nodes, "write_reply"]:
        assert len(spans.get(node, [])) == 1, (node, sorted(spans))
    (turn,) = spans["conversation_turn"]
    assert turn.parent is None
    assert turn.attributes is not None
    assert turn.attributes["langfuse.session.id"] == chat.session_id
    assert turn.attributes["appointments.company_id"] == str(desk.tenant.company_id)
    for node in nodes:
        (span,) = spans[node]
        assert span.parent is not None
        assert span.parent.span_id == turn.context.span_id
        assert span.context.trace_id == turn.context.trace_id


async def test_T_P9_01_model_node_span_carries_model_tokens_and_cost(
    chat: Chat, exporter: InMemorySpanExporter
) -> None:
    await chat.start(language="en")
    exporter.clear()
    chat.models.for_node_model("understand_message").reports(
        "anthropic", "claude-haiku-5-5", input_tokens=1200, output_tokens=300
    )
    await chat.say(TEXT, understood(service_text="cardiology"))

    (span,) = _by_name(exporter.get_finished_spans())["understand_message"]
    attributes = dict(span.attributes or {})
    assert attributes["langfuse.observation.type"] == "generation"
    assert attributes["gen_ai.system"] == "anthropic"
    assert attributes["gen_ai.request.model"] == "claude-haiku-5-5"
    assert attributes["gen_ai.usage.input_tokens"] == 1200
    assert attributes["gen_ai.usage.output_tokens"] == 300
    # claude-haiku-5-5: 1.00 USD per million input tokens, 5.00 per million output tokens
    expected = Decimal("1200") * Decimal("1.00") / 10**6 + Decimal("300") * Decimal("5.00") / 10**6
    assert attributes["gen_ai.usage.cost"] == pytest.approx(float(expected))
    (plain,) = _by_name(exporter.get_finished_spans())["booking_actions"]
    assert (plain.attributes or {})["langfuse.observation.type"] == "span"
    assert "gen_ai.request.model" not in (plain.attributes or {})


async def test_T_P9_01_retries_and_escalation_add_up_in_the_node_span(
    chat: Chat, exporter: InMemorySpanExporter
) -> None:
    await chat.start(language="en")
    exporter.clear()
    node = chat.models.for_node_model("understand_message")
    node.reports("anthropic", "claude-haiku-5-5", input_tokens=100, output_tokens=10)
    chat.models.escalation.reports(
        "anthropic", "claude-sonnet-5-5", input_tokens=200, output_tokens=20
    )
    node.script({"intent": "nonsense"}, {"intent": "nonsense"})
    chat.models.escalation.script(understood(service_text="cardiology"))
    await chat.say(TEXT)

    (span,) = _by_name(exporter.get_finished_spans())["understand_message"]
    attributes = dict(span.attributes or {})
    assert attributes["gen_ai.request.model"] == "claude-haiku-5-5,claude-sonnet-5-5"
    assert attributes["gen_ai.usage.input_tokens"] == 400
    assert attributes["gen_ai.usage.output_tokens"] == 40
    assert attributes["appointments.model_calls"] == 3


async def test_T_P9_01_unknown_model_price_leaves_cost_out(
    chat: Chat, exporter: InMemorySpanExporter
) -> None:
    await chat.start(language="en")
    exporter.clear()
    chat.models.for_node_model("understand_message").reports(
        "ollama", "llama-local", input_tokens=10, output_tokens=5
    )
    await chat.say(TEXT, understood(service_text="cardiology"))

    (span,) = _by_name(exporter.get_finished_spans())["understand_message"]
    assert "gen_ai.usage.cost" not in (span.attributes or {})
    assert (span.attributes or {})["gen_ai.usage.input_tokens"] == 10


async def test_T_P9_01_spans_carry_no_message_text_or_contact(
    chat: Chat, exporter: InMemorySpanExporter
) -> None:
    await chat.start(language="en")
    await chat.say(TEXT, understood(service_text="cardiology"))
    for span in exporter.get_finished_spans():
        values = " ".join(str(v) for v in (span.attributes or {}).values())
        assert TEXT not in values
        assert PHONE not in values
        assert "Ana Pop" not in values
