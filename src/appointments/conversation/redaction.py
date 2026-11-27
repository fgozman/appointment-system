"""Model inputs never carry one-time codes or values of `sensitive` booking fields (SPEC 12.4,
T-P8-14). Every node gets its models through `RedactingModels`, which masks the session's
sensitive values and any 6-digit number (a code) in both prompts before the call."""

import re
import uuid
from collections.abc import Iterable

from pydantic import BaseModel

from appointments.ports.chat_model import ChatModel, ChatModelFactory

CODE = re.compile(r"(?<!\d)\d{6}(?!\d)")
MIN_SECRET = 3  # shorter values would mask ordinary words


def redact(text: str, secrets: Iterable[str]) -> str:
    for secret in sorted({s for s in secrets if len(s) >= MIN_SECRET}, key=len, reverse=True):
        text = text.replace(secret, "[sensitive]")
    return CODE.sub("[code]", text)


class _RedactingModel:
    def __init__(self, model: ChatModel, secrets: tuple[str, ...]) -> None:
        self._model = model
        self._secrets = secrets

    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        return await self._model.structured(
            schema, redact(system, self._secrets), redact(user, self._secrets)
        )


class RedactingModels:
    def __init__(self, models: ChatModelFactory, secrets: Iterable[str]) -> None:
        self._models = models
        self._secrets = tuple(secrets)

    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        model = await self._models.for_node(node, company_id, escalation)
        return _RedactingModel(model, self._secrets)
