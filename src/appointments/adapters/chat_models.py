"""LangChain chat models built from the model registry (SPEC 12.3, `ChatModelFactory`).

Credentials come from each provider's standard environment variables (`ANTHROPIC_API_KEY`,
`OPENAI_API_KEY`, AWS and Google default credentials with `AWS_REGION`,
`GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`); Ollama needs only its `base_url`.
Building a model never calls the network.
"""

import functools
import logging
import os
import uuid
from dataclasses import dataclass
from typing import Any, cast

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ValidationError

from appointments.conversation.registry import ModelRegistry, ModelSpec
from appointments.observability.tracing import record_model_call
from appointments.ports.chat_model import ChatModel, InvalidModelOutputError, ModelUnavailableError

log = logging.getLogger(__name__)
ESCALATE_NODE = "escalate"


def build_chat_model(spec: ModelSpec, model: str | None = None) -> BaseChatModel:
    """The LangChain model of `spec`, or `model` of the same provider and settings."""
    name = model or spec.model
    timeout = None if spec.timeout_ms is None else spec.timeout_ms / 1000
    common: dict[str, Any] = {"temperature": spec.temperature, "max_tokens": spec.max_tokens}
    common = {k: v for k, v in common.items() if v is not None}
    try:
        return cast(BaseChatModel, _build(spec, name, timeout, common))
    except Exception as error:  # missing credentials, bad settings
        raise ModelUnavailableError(f"cannot build a {spec.provider} model") from error


def _build(spec: ModelSpec, name: str, timeout: float | None, common: dict[str, Any]) -> Any:
    match spec.provider:
        case "anthropic":
            from langchain_anthropic import ChatAnthropic

            return ChatAnthropic(model=name, timeout=timeout, max_retries=1, **common)
        case "openai_compatible":
            from langchain_openai import ChatOpenAI

            return ChatOpenAI(
                model=name, base_url=spec.base_url, timeout=timeout, max_retries=1, **common
            )
        case "ollama":
            from langchain_ollama import ChatOllama

            tokens = common.pop("max_tokens", None)
            return ChatOllama(
                model=name,
                base_url=spec.base_url,
                num_predict=tokens,
                client_kwargs={} if timeout is None else {"timeout": timeout},
                **common,
            )
        case "bedrock":
            from botocore.config import Config
            from langchain_aws import ChatBedrockConverse

            timeouts = (
                {} if timeout is None else {"connect_timeout": timeout, "read_timeout": timeout}
            )
            config = Config(retries={"total_max_attempts": 2, "mode": "standard"}, **timeouts)
            return ChatBedrockConverse(
                model_id=name, region_name=os.environ.get("AWS_REGION"), config=config, **common
            )
        case "vertex":
            from langchain_google_vertexai import ChatVertexAI

            return ChatVertexAI(
                model_name=name,
                project=os.environ.get("GOOGLE_CLOUD_PROJECT"),
                location=os.environ.get("GOOGLE_CLOUD_LOCATION"),
                timeout=timeout,
                **common,
            )
    raise ValueError(f"unknown provider {spec.provider}")


@functools.cache
def provider_errors() -> tuple[type[BaseException], ...]:
    """What a provider or its transport raises when it cannot answer (the fallback's cue);
    anything else (a bug, a model without structured output) propagates."""
    import anthropic
    import botocore.exceptions
    import httpx
    import ollama
    import openai
    from google.api_core import exceptions as google

    return (
        anthropic.APIError,
        openai.APIError,
        botocore.exceptions.BotoCoreError,
        botocore.exceptions.ClientError,
        google.GoogleAPICallError,
        google.RetryError,
        ollama.ResponseError,
        httpx.HTTPError,
        TimeoutError,
        ConnectionError,
    )


@dataclass
class Usage:
    """Tokens reported by the provider (evaluations, Phase 9 traces)."""

    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, raw: Any) -> tuple[int, int]:
        """Adds one call; returns its (input, output) tokens."""
        self.calls += 1
        reported = getattr(raw, "usage_metadata", None) or {}
        tokens = int(reported.get("input_tokens", 0)), int(reported.get("output_tokens", 0))
        self.input_tokens += tokens[0]
        self.output_tokens += tokens[1]
        return tokens


class LangChainChatModel:
    """Structured output from the first model that answers; the rest are fallbacks for
    provider errors (not for invalid output, which the caller handles). `labels` names each
    model as (provider, model) for traces (T-P9-01)."""

    def __init__(
        self, models: list[BaseChatModel], labels: list[tuple[str, str]] | None = None
    ) -> None:
        self.models = models
        self.labels = labels or [("unknown", _model_name(m)) for m in models]
        self.usage = Usage()

    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        messages = [SystemMessage(system), HumanMessage(user)]
        for model, (provider, name) in zip(self.models, self.labels, strict=True):
            runnable = model.with_structured_output(schema, include_raw=True)
            try:
                result = await runnable.ainvoke(messages)
            except provider_errors() as error:  # the provider cannot answer: try the fallback
                log.warning(
                    "model call failed",
                    extra={"provider": provider, "model": name, "error_type": type(error).__name__},
                )
                continue
            answer = cast(dict[str, Any], result)
            record_model_call(provider, name, *self.usage.add(answer.get("raw")))
            return _parsed(schema, answer)
        raise ModelUnavailableError("no model answered")


def _model_name(model: BaseChatModel) -> str:
    for attribute in ("model", "model_name", "model_id"):
        value = getattr(model, attribute, None)
        if isinstance(value, str):
            return value
    return "unknown"


def _parsed[T: BaseModel](schema: type[T], result: dict[str, Any]) -> T:
    if result.get("parsing_error") is not None:
        raise InvalidModelOutputError(str(result["parsing_error"]))
    parsed = result.get("parsed")
    try:
        return parsed if isinstance(parsed, schema) else schema.model_validate(parsed)
    except ValidationError as error:
        raise InvalidModelOutputError(str(error)) from None


class RegistryChatModelFactory:
    def __init__(
        self, registry: ModelRegistry, blocked_providers: frozenset[str] = frozenset()
    ) -> None:
        self._registry = registry
        # Production blocks `anthropic`, the direct API (SPEC 12.3, T-D-19).
        self.blocked_providers = blocked_providers

    def _allowed(self, spec: ModelSpec) -> ModelSpec:
        if spec.provider in self.blocked_providers:
            raise ModelUnavailableError(f"provider {spec.provider} is blocked in this environment")
        return spec

    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        spec = await self._registry.resolve(node, company_id)
        if escalation:
            if spec is not None and spec.escalation_model:
                self._allowed(spec)
                return LangChainChatModel(
                    [build_chat_model(spec, spec.escalation_model)],
                    [(spec.provider, spec.escalation_model)],
                )
            spec = await self._registry.resolve(ESCALATE_NODE, company_id)
        if spec is None:
            raise ModelUnavailableError(f"no model assigned to {node}")
        self._allowed(spec)
        names = [spec.model, *([spec.fallback_model] if spec.fallback_model else [])]
        models = [build_chat_model(spec, name) for name in names]
        return LangChainChatModel(models, [(spec.provider, name) for name in names])
