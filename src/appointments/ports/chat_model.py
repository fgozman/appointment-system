"""Language models (SPEC 4.3 `ChatModelFactory`, 12.3). Nodes ask the factory for the model
of their registry entry and get validated structured output; they never write to the
database. Phase 8 builds the LangChain-backed factory; until then `UnconfiguredChatModels`."""

import uuid
from typing import Protocol

from pydantic import BaseModel


class ModelUnavailableError(Exception):
    """No model is configured, or the call failed; the caller degrades gracefully."""


class ChatModel(Protocol):
    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        """Raises `ModelUnavailableError`, or `pydantic.ValidationError` for bad output."""
        ...


class ChatModelFactory(Protocol):
    async def for_node(self, node: str, company_id: uuid.UUID) -> ChatModel: ...


class UnconfiguredChatModels:
    async def for_node(self, node: str, company_id: uuid.UUID) -> ChatModel:
        raise ModelUnavailableError("no model provider configured")
