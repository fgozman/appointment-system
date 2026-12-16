"""T-P8-17 (opt-in, `uv run pytest -m eval`): the reported scenario end to end through
`/v1/sessions` with a real `understand_message` model: pick the service, pick the
resource, then type the day and the time → the summary of that slot (held), not
"nothing free". Other model nodes stay fakes. Test data only. Never in CI.
"""

import os
import uuid
from datetime import timedelta

import pytest

from appointments.adapters.chat_models import LangChainChatModel, build_chat_model
from appointments.conversation.registry import ModelSpec
from appointments.ports.chat_model import ChatModel
from tests.api.booking import TUESDAY, Desk, desk, local, utc
from tests.api.conversation import Chat, chat, reply_ids, text_of
from tests.eval.harness import parse_models, skip_unless_credentials
from tests.fakes.chat_model import FakeChatModelFactory

__all__ = ["chat", "desk"]
pytestmark = pytest.mark.eval

NEXT_TUESDAY = TUESDAY + timedelta(days=7)
(PROVIDER, MODEL, BASE_URL), *_ = parse_models(
    os.environ.get("EVAL_MODELS", "anthropic:claude-haiku-5-5")
)


class RealUnderstanding(FakeChatModelFactory):
    """`understand_message` (and its escalation) use the real model; the rest stay fakes."""

    def __init__(self) -> None:
        super().__init__()
        spec = ModelSpec(PROVIDER, MODEL, BASE_URL)
        self.real = LangChainChatModel([build_chat_model(spec)])

    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        if node == "understand_message":
            return self.real
        return await super().for_node(node, company_id, escalation)


@pytest.fixture
def chat_models() -> FakeChatModelFactory:
    skip_unless_credentials(PROVIDER)  # before building the real model
    return RealUnderstanding()


@pytest.mark.parametrize(
    ("language", "text", "hh", "mm"),
    [
        ("ro", "10.03 la 10:30", 10, 30),
        ("ro", "pe 10 martie la ora 10 și 30 de minute", 10, 30),
        ("en", "10/03 at 11:00", 11, 0),
        ("en", "Tuesday 10 March at half past nine", 9, 30),
    ],
)
async def test_T_P8_17_resource_then_typed_day_and_time_holds_that_slot(
    chat: Chat, desk: Desk, language: str, text: str, hh: int, mm: int
) -> None:
    await desk.resource("Dr. Ionescu")
    await chat.start(language=language)
    asked = await chat.pick(f"service:{desk.service_id}")
    assert f"resource:{desk.resource_id}" in reply_ids(asked)
    listed = await chat.pick(f"resource:{desk.resource_id}")
    assert listed["slots"]

    summary = await chat.say(text)

    assert summary["summary"] is not None, text_of(summary)
    assert utc(summary["summary"]["start"]) == local(NEXT_TUESDAY, hh, mm)
    assert summary["summary"]["resource"] == "Dr. Popescu"
    done = await chat.pick("confirm")
    assert done["appointment"]["status"] == "booked"
