"""Counts model calls per node and outcome, and escalations, for the `ModelErrors` alert
(DEPLOYMENT.md 13.2). Wraps any `ChatModelFactory`."""

import uuid

from pydantic import BaseModel, ValidationError

from appointments.observability.metrics import MODEL_CALLS, MODEL_ESCALATIONS
from appointments.ports.chat_model import (
    ChatModel,
    ChatModelFactory,
    InvalidModelOutputError,
    ModelUnavailableError,
)


class _MeteredModel:
    def __init__(self, model: ChatModel, node: str) -> None:
        self._model = model
        self._node = node

    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        try:
            answer = await self._model.structured(schema, system, user)
        except ModelUnavailableError:
            MODEL_CALLS.inc(node=self._node, outcome="unavailable")
            raise
        except (InvalidModelOutputError, ValidationError):
            MODEL_CALLS.inc(node=self._node, outcome="invalid")
            raise
        MODEL_CALLS.inc(node=self._node, outcome="ok")
        return answer


class MeteredModels:
    def __init__(self, models: ChatModelFactory) -> None:
        self._models = models

    @property
    def inner(self) -> ChatModelFactory:
        return self._models

    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        if escalation:
            MODEL_ESCALATIONS.inc(node=node)
        try:
            model = await self._models.for_node(node, company_id, escalation)
        except ModelUnavailableError:
            MODEL_CALLS.inc(node=node, outcome="unavailable")
            raise
        return _MeteredModel(model, node)
