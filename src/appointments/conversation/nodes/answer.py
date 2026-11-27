"""`answer_question` (SPEC 12.1, Flow A4): the small model only picks which of the company's
FAQ entries answers the question; the reply is that entry's stored answer, so answers come
only from FAQ content. Then the client is asked the pending question again."""

import logging
import uuid
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from appointments.conversation.deps import Deps
from appointments.conversation.state import Reply, State
from appointments.db.models import FaqEntry
from appointments.ports.chat_model import InvalidModelOutputError, ModelUnavailableError

log = logging.getLogger(__name__)
NODE = "answer_question"
SYSTEM = (
    "A client of a company asked a question. Answer ONLY by choosing the number of the FAQ "
    "entry below that answers it; use null if none does. Never answer from anything else.\n"
    "{entries}"
)


class FaqPick(BaseModel):
    faq_number: int | None


async def answer_question(state: State, deps: Deps) -> dict[str, Any]:
    entries = await _entries(state, deps)
    answer = await _pick(state, deps, entries) if entries else None
    reply: Reply = (
        {"key": "faq_answer", "values": {"answer": answer}}
        if answer
        else {"key": "faq_unknown", "values": {}}
    )
    prompt = state.get("prompt") or {}
    return {
        "replies": [reply, *prompt.get("replies", [])],
        "quick_replies": prompt.get("quick_replies", []),
        "slots": prompt.get("slots", []),
        "summary": prompt.get("summary"),
    }


async def _entries(state: State, deps: Deps) -> list[dict[str, Any]]:
    """Entries in the session language; all entries when there are none in it."""
    async with deps.tenant(state) as conn:
        query = select(FaqEntry.question, FaqEntry.answer, FaqEntry.language).order_by(
            FaqEntry.question, FaqEntry.id
        )
        rows = [dict(r) for r in (await conn.execute(query)).mappings()]
    own = [r for r in rows if r["language"] == state.get("language")]
    return own or rows


async def _pick(state: State, deps: Deps, entries: list[dict[str, Any]]) -> str | None:
    listed = "\n".join(
        f"{n}. Q: {e['question']}\n   A: {e['answer']}" for n, e in enumerate(entries, start=1)
    )
    try:
        model = await deps.models_for(state).for_node(NODE, uuid.UUID(state["company_id"]))
        pick = await model.structured(
            FaqPick, SYSTEM.format(entries=listed), str(state.get("inbound") or "")
        )
    except (ModelUnavailableError, ValidationError, InvalidModelOutputError):
        log.info("question not answered", extra={"node": NODE})
        return None
    if pick.faq_number is None or not 1 <= pick.faq_number <= len(entries):
        return None
    return str(entries[pick.faq_number - 1]["answer"])
