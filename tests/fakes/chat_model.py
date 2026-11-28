import uuid
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from appointments.observability.tracing import record_model_call
from appointments.ports.chat_model import ChatModel, ModelUnavailableError


@dataclass(frozen=True)
class Prompt:
    schema: type[BaseModel]
    system: str
    user: str


class FakeChatModel:
    """Returns scripted structured outputs in order (dicts are validated against the
    requested schema; exceptions are raised); records every prompt. With `reports`, every
    answered call reports its model and tokens to the trace, as the LangChain adapter does."""

    def __init__(self) -> None:
        self.calls: list[Prompt] = []
        self._outputs: list[Any] = []
        self._usage: tuple[str, str, int, int] | None = None

    def script(self, *outputs: Any) -> None:
        self._outputs.extend(outputs)

    def reports(self, provider: str, model: str, input_tokens: int, output_tokens: int) -> None:
        self._usage = (provider, model, input_tokens, output_tokens)

    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        self.calls.append(Prompt(schema, system, user))
        if not self._outputs:
            raise ModelUnavailableError("no scripted output left")
        if self._usage is not None:
            record_model_call(*self._usage)
        output = self._outputs.pop(0)
        if isinstance(output, Exception):
            raise output
        return schema.model_validate(output)


class FakeChatModelFactory:
    """One scripted model per node (`for_node_model`), else the shared `model`; escalations
    get `escalation`."""

    def __init__(self, model: FakeChatModel | None = None) -> None:
        self.model = model or FakeChatModel()
        self.escalation = FakeChatModel()
        self.nodes: dict[str, FakeChatModel] = {}
        self.calls: list[tuple[str, uuid.UUID]] = []
        self.unavailable: set[str] = set()

    def for_node_model(self, node: str) -> FakeChatModel:
        return self.nodes.setdefault(node, FakeChatModel())

    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        self.calls.append((f"{node}:escalation" if escalation else node, company_id))
        if node in self.unavailable:
            raise ModelUnavailableError(f"{node} unavailable")
        if escalation:
            return self.escalation
        return self.nodes.get(node, self.model)

    def prompts(self) -> list[Prompt]:
        """Every prompt any model of this factory received."""
        models = [self.model, self.escalation, *self.nodes.values()]
        return [call for model in models for call in model.calls]
