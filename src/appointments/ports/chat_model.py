"""Language models (SPEC 4.3 `ChatModelFactory`, 12.3). Nodes ask the factory for the model
of their registry entry and get validated structured output; they never write to the
database. `adapters.chat_models.RegistryChatModelFactory` builds them from the registry."""

import uuid
from typing import Protocol

from pydantic import BaseModel


class ModelUnavailableError(Exception):
    """No model is configured, or the call failed; the caller degrades gracefully."""


class InvalidModelOutputError(Exception):
    """The model answered, but not in the requested schema; the message says why."""


class ChatModel(Protocol):
    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        """Raises `ModelUnavailableError`, or `InvalidModelOutputError` /
        `pydantic.ValidationError` for bad output."""
        ...


class ChatModelFactory(Protocol):
    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        """`escalation`: the node's `escalation_model`, else the `escalate` node's model."""
        ...


class UnconfiguredChatModels:
    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        raise ModelUnavailableError("no model provider configured")
