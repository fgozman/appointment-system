import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from appointments.ports.chat_model import ChatModel, ModelUnavailableError


@dataclass(frozen=True)
class Prompt:
    schema: type[BaseModel]
    system: str
    user: str


class FakeChatModel:
    """Returns scripted structured outputs in order (dicts are validated against the
    requested schema; exceptions are raised); records every prompt."""

    def __init__(self) -> None:
        self.calls: list[Prompt] = []
        self._outputs: list[Any] = []

    def script(self, *outputs: Any) -> None:
        self._outputs.extend(outputs)

    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        self.calls.append(Prompt(schema, system, user))
        if not self._outputs:
            raise ModelUnavailableError("no scripted output left")
        output = self._outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        return schema.model_validate(output)


class FakeChatModelFactory:
    def __init__(self, model: FakeChatModel | None = None) -> None:
        self.model = model or FakeChatModel()
        self.calls: list[tuple[str, uuid.UUID]] = []

    async def for_node(self, node: str, company_id: uuid.UUID) -> ChatModel:
        self.calls.append((node, company_id))
        return self.model
