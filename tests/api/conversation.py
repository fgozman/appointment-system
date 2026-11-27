"""Shared setup for Conversation API tests (SPEC 10.2 Conversation, Flow A, Phase 8).

Same clock and desk as `tests.api.booking`: Monday 2 March 2026 09:00 UTC; the desk works
Tuesdays 09:00-12:00 Bucharest time; the service is "Consultație cardiologie" (30 minutes,
150 RON). Models are `FakeChatModel`s scripted per node.
"""

from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from tests.api.booking import PHONE, Desk
from tests.api.conftest import bearer
from tests.fakes.chat_model import FakeChatModelFactory

CARDIO = "Consultație cardiologie"


def understood(**values: Any) -> dict[str, Any]:
    """A valid `understand_message` output (SPEC 12.2)."""
    return {"intent": "book", "confidence": 0.9, **values}


@dataclass
class Chat:
    api: httpx.AsyncClient
    desk: Desk
    models: FakeChatModelFactory
    key: str
    session_id: str = ""
    turns: list[dict[str, Any]] = field(default_factory=list)

    @property
    def headers(self) -> dict[str, str]:
        return bearer(self.key)

    async def start(
        self, expect: int = 201, client_token: str | None = None, **body: Any
    ) -> dict[str, Any]:
        payload = {"channel": "chat", "client": {"phone": PHONE, "name": "Ana Pop"}, **body}
        headers = self.headers | ({"X-Client-Token": client_token} if client_token else {})
        response = await self.api.post("/v1/sessions", json=payload, headers=headers)
        assert response.status_code == expect, response.text
        turn: dict[str, Any] = response.json()
        if expect == 201:
            self.session_id = turn["session"]["id"]
            self.turns.append(turn)
        return turn

    async def send(self, expect: int = 200, **body: Any) -> dict[str, Any]:
        response = await self.api.post(
            f"/v1/sessions/{self.session_id}/messages", json=body, headers=self.headers
        )
        assert response.status_code == expect, response.text
        turn: dict[str, Any] = response.json()
        if expect == 200:
            self.turns.append(turn)
        return turn

    async def say(self, text: str, understanding: dict[str, Any] | None = None) -> dict[str, Any]:
        """Free text; `understanding` is what the scripted model extracts from it."""
        if understanding is not None:
            self.models.for_node_model("understand_message").script(understanding)
        return await self.send(text=text)

    async def pick(self, quick_reply_id: str) -> dict[str, Any]:
        return await self.send(quick_reply_id=quick_reply_id)


def text_of(turn: dict[str, Any]) -> str:
    return "\n".join(m["text"] for m in turn["messages"])


def reply_ids(turn: dict[str, Any]) -> list[str]:
    return [q["id"] for q in turn["quick_replies"]]


@pytest.fixture
async def chat(api: httpx.AsyncClient, desk: Desk, chat_models: FakeChatModelFactory) -> Chat:
    await desk.set_service(name=CARDIO)
    key = await desk.tenant.api_key(("conversation",))
    return Chat(api, desk, chat_models, key)
