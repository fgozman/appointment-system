"""T-P8-01: model registry resolution and the registry-backed `ChatModelFactory` (SPEC 12.3).

Models are only constructed here: nothing may reach the network (respx refuses every call).
"""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
import respx
from langchain_anthropic import ChatAnthropic
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from appointments.adapters.chat_models import (
    LangChainChatModel,
    RegistryChatModelFactory,
    build_chat_model,
)
from appointments.conversation.registry import ModelRegistry, ModelSpec
from appointments.ports.chat_model import ModelUnavailableError
from tests.api.database import SharedConnectionDatabase
from tests.fakes.clock import FakeClock
from tests.integration import factories

NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def no_network() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_mocked=True, assert_all_called=False) as router:
        yield router


@pytest.fixture(autouse=True)
def credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai-key")


async def _assign(conn: AsyncConnection, company_id: uuid.UUID | None, **values: Any) -> None:
    row = {"company_id": company_id, "node": "understand_message", **values}
    columns = ", ".join(row)
    params = ", ".join(f":{k}" for k in row)
    await conn.execute(text(f"INSERT INTO model_registry ({columns}) VALUES ({params})"), row)


@pytest.fixture
async def company(db_connection: AsyncConnection) -> uuid.UUID:
    await db_connection.execute(text("DELETE FROM model_registry"))
    return await factories.create_company(db_connection)


def _registry(conn: AsyncConnection, clock: FakeClock) -> ModelRegistry:
    return ModelRegistry(SharedConnectionDatabase(conn), clock)


async def test_T_P8_01_company_row_overrides_the_global_row(
    db_connection: AsyncConnection, company: uuid.UUID
) -> None:
    other = await factories.create_company(db_connection)
    await _assign(db_connection, None, provider="anthropic", model="claude-haiku-5-5")
    await _assign(db_connection, company, provider="ollama", model="llama3", base_url="http://o")
    registry = _registry(db_connection, FakeClock(NOW))

    own = await registry.resolve("understand_message", company)
    assert own == ModelSpec(provider="ollama", model="llama3", base_url="http://o")
    fallback = await registry.resolve("understand_message", other)
    assert fallback is not None
    assert (fallback.provider, fallback.model) == ("anthropic", "claude-haiku-5-5")
    assert await registry.resolve("write_reply", company) is None


async def test_T_P8_01_registry_is_cached_for_60_seconds(
    db_connection: AsyncConnection, company: uuid.UUID
) -> None:
    clock = FakeClock(NOW)
    registry = _registry(db_connection, clock)
    await _assign(db_connection, None, provider="anthropic", model="claude-haiku-5-5")
    assert (await registry.resolve("understand_message", company)) is not None

    await db_connection.execute(text("UPDATE model_registry SET model = 'claude-sonnet-5-5'"))
    clock.advance(timedelta(seconds=59))
    cached = await registry.resolve("understand_message", company)
    assert cached is not None
    assert cached.model == "claude-haiku-5-5"
    clock.advance(timedelta(seconds=1))
    fresh = await registry.resolve("understand_message", company)
    assert fresh is not None
    assert fresh.model == "claude-sonnet-5-5"


def test_T_P8_01_builds_anthropic() -> None:
    spec = ModelSpec(
        provider="anthropic",
        model="claude-haiku-5-5",
        temperature=0.2,
        max_tokens=300,
        timeout_ms=4000,
    )
    model = build_chat_model(spec)
    assert isinstance(model, ChatAnthropic)
    assert model.model == "claude-haiku-5-5"
    assert model.temperature == 0.2
    assert model.max_tokens == 300
    assert model.default_request_timeout == 4.0


def test_T_P8_01_builds_openai_compatible_with_base_url() -> None:
    spec = ModelSpec(
        provider="openai_compatible", model="mistral-small", base_url="https://llm.example.eu/v1"
    )
    model = build_chat_model(spec)
    assert isinstance(model, ChatOpenAI)
    assert model.model_name == "mistral-small"
    assert model.openai_api_base == "https://llm.example.eu/v1"


def test_T_P8_01_builds_ollama() -> None:
    spec = ModelSpec(provider="ollama", model="llama3.1", base_url="http://ollama:11434")
    model = build_chat_model(spec)
    assert isinstance(model, ChatOllama)
    assert (model.model, model.base_url) == ("llama3.1", "http://ollama:11434")


def test_T_P8_01_builds_bedrock_and_vertex_in_their_eu_regions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from langchain_aws import ChatBedrockConverse
    from langchain_google_vertexai import ChatVertexAI

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "europe-west4")
    bedrock = build_chat_model(ModelSpec(provider="bedrock", model="eu.anthropic.claude"))
    assert isinstance(bedrock, ChatBedrockConverse)
    assert (bedrock.model_id, bedrock.region_name) == ("eu.anthropic.claude", "eu-central-1")
    vertex = build_chat_model(ModelSpec(provider="vertex", model="gemini-2.5-flash"))
    assert isinstance(vertex, ChatVertexAI)
    assert (vertex.model_name, vertex.location) == ("gemini-2.5-flash", "europe-west4")


def test_T_P8_01_bedrock_and_ollama_get_the_registry_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    monkeypatch.setenv("AWS_REGION", "eu-central-1")
    bedrock = build_chat_model(ModelSpec(provider="bedrock", model="eu.m", timeout_ms=4500))
    config = bedrock.config  # type: ignore[attr-defined]
    assert (config.connect_timeout, config.read_timeout) == (4.5, 4.5)
    assert config.retries == {"total_max_attempts": 2, "mode": "standard"}
    ollama = build_chat_model(
        ModelSpec(provider="ollama", model="llama3.1", base_url="http://o:11434", timeout_ms=4500)
    )
    assert isinstance(ollama, ChatOllama)
    assert ollama.client_kwargs == {"timeout": 4.5}


def test_T_P8_01_a_named_model_replaces_the_registry_model() -> None:
    spec = ModelSpec(provider="anthropic", model="claude-haiku-5-5")
    model = build_chat_model(spec, "claude-sonnet-5-5")
    assert isinstance(model, ChatAnthropic)
    assert model.model == "claude-sonnet-5-5"


def test_T_P8_01_openai_compatible_without_credentials_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    spec = ModelSpec(provider="openai_compatible", model="m", base_url="https://llm.example.eu")
    with pytest.raises(ModelUnavailableError):
        build_chat_model(spec)


async def test_T_P8_01_factory_builds_the_node_model_and_its_escalation(
    db_connection: AsyncConnection, company: uuid.UUID
) -> None:
    await _assign(
        db_connection,
        None,
        provider="anthropic",
        model="claude-haiku-5-5",
        fallback_model="claude-haiku-4-5",
        escalation_model="claude-sonnet-5-5",
    )
    factory = RegistryChatModelFactory(_registry(db_connection, FakeClock(NOW)))

    model = await factory.for_node("understand_message", company)
    assert isinstance(model, LangChainChatModel)
    assert [m.model for m in model.models] == ["claude-haiku-5-5", "claude-haiku-4-5"]  # type: ignore[attr-defined]
    escalated = await factory.for_node("understand_message", company, escalation=True)
    assert isinstance(escalated, LangChainChatModel)
    assert [m.model for m in escalated.models] == ["claude-sonnet-5-5"]  # type: ignore[attr-defined]


async def test_T_P8_01_escalation_without_a_model_uses_the_escalate_node(
    db_connection: AsyncConnection, company: uuid.UUID
) -> None:
    await _assign(db_connection, None, provider="anthropic", model="claude-haiku-5-5")
    await _assign(
        db_connection, None, provider="anthropic", model="claude-sonnet-5-5", node="escalate"
    )
    factory = RegistryChatModelFactory(_registry(db_connection, FakeClock(NOW)))
    escalated = await factory.for_node("understand_message", company, escalation=True)
    assert isinstance(escalated, LangChainChatModel)
    assert [m.model for m in escalated.models] == ["claude-sonnet-5-5"]  # type: ignore[attr-defined]


async def test_T_P8_01_unassigned_node_is_unavailable(
    db_connection: AsyncConnection, company: uuid.UUID
) -> None:
    factory = RegistryChatModelFactory(_registry(db_connection, FakeClock(NOW)))
    with pytest.raises(ModelUnavailableError):
        await factory.for_node("write_reply", company)


class _Answer(BaseModel):
    value: int


class _ScriptedLangChain:
    """Stands in for a LangChain chat model: `with_structured_output` returns itself."""

    def __init__(self, *results: Any) -> None:
        self.results = list(results)
        self.prompts: list[Any] = []

    def with_structured_output(self, schema: Any, include_raw: bool) -> "_ScriptedLangChain":
        assert include_raw
        return self

    async def ainvoke(self, messages: Any) -> Any:
        self.prompts.append(messages)
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


async def test_T_P8_01_structured_output_validated_with_fallback_on_provider_error() -> None:
    primary = _ScriptedLangChain(httpx.ConnectError("overloaded"))
    fallback = _ScriptedLangChain({"parsed": _Answer(value=3), "parsing_error": None})
    model = LangChainChatModel([primary, fallback])  # type: ignore[list-item]
    assert await model.structured(_Answer, "system", "user") == _Answer(value=3)
    assert len(fallback.prompts) == 1


async def test_T_P8_01_fallback_is_logged_with_the_error_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    primary = _ScriptedLangChain(httpx.ReadTimeout("slow"))
    fallback = _ScriptedLangChain({"parsed": _Answer(value=3), "parsing_error": None})
    model = LangChainChatModel([primary, fallback])  # type: ignore[list-item]
    await model.structured(_Answer, "system", "user")
    (record,) = [r for r in caplog.records if r.message == "model call failed"]
    assert record.error_type == "ReadTimeout"  # type: ignore[attr-defined]


async def test_T_P8_01_a_programming_error_is_not_a_provider_outage() -> None:
    broken = _ScriptedLangChain(NotImplementedError("no structured output"))
    fallback = _ScriptedLangChain({"parsed": _Answer(value=3), "parsing_error": None})
    model = LangChainChatModel([broken, fallback])  # type: ignore[list-item]
    with pytest.raises(NotImplementedError):
        await model.structured(_Answer, "s", "u")
    assert fallback.prompts == []


async def test_T_P8_01_invalid_structured_output_raises_invalid_output() -> None:
    from appointments.ports.chat_model import InvalidModelOutputError

    bad = _ScriptedLangChain({"parsed": None, "parsing_error": ValueError("value: missing")})
    with pytest.raises(InvalidModelOutputError, match="value: missing"):
        await LangChainChatModel([bad]).structured(_Answer, "s", "u")  # type: ignore[list-item]


async def test_T_P8_01_every_model_failing_is_unavailable() -> None:
    down = _ScriptedLangChain(TimeoutError("down"))
    with pytest.raises(ModelUnavailableError):
        await LangChainChatModel([down]).structured(_Answer, "s", "u")  # type: ignore[list-item]


async def test_T_P8_17_token_usage_is_counted_per_model() -> None:
    from langchain_core.messages import AIMessage

    raw = AIMessage(
        content="", usage_metadata={"input_tokens": 120, "output_tokens": 15, "total_tokens": 135}
    )
    answer = {"raw": raw, "parsed": _Answer(value=1), "parsing_error": None}
    model = LangChainChatModel([_ScriptedLangChain(answer, answer)])  # type: ignore[list-item]
    await model.structured(_Answer, "s", "u")
    await model.structured(_Answer, "s", "u")
    assert (model.usage.calls, model.usage.input_tokens, model.usage.output_tokens) == (2, 240, 30)


async def test_T_D_19_blocked_provider_is_unavailable_in_production(
    db_connection: AsyncConnection, company: uuid.UUID
) -> None:
    await _assign(
        db_connection,
        None,
        provider="anthropic",
        model="claude-haiku-5-5",
        escalation_model="claude-sonnet-5-5",
    )
    await _assign(
        db_connection, None, provider="anthropic", model="claude-sonnet-5-5", node="escalate"
    )
    factory = RegistryChatModelFactory(
        _registry(db_connection, FakeClock(NOW)), blocked_providers=frozenset({"anthropic"})
    )
    with pytest.raises(ModelUnavailableError, match="anthropic"):
        await factory.for_node("understand_message", company)
    with pytest.raises(ModelUnavailableError, match="anthropic"):
        await factory.for_node("understand_message", company, escalation=True)
    with pytest.raises(ModelUnavailableError, match="anthropic"):
        await factory.for_node("write_reply", company, escalation=True)  # the escalate node
