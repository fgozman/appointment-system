"""`handoff_summary` (SPEC 12.1, Flow A5): the conversation goes to staff. The small model
summarises the transcript for them (a fixed summary when it cannot); an inbox item is
created (which alerts staff), the session's holds are released and the client is told
staff will follow up. The session ends `handed_off`."""

import logging
import uuid
from typing import Any

from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select

from appointments.conversation.deps import Deps
from appointments.conversation.state import State
from appointments.db.models import Message
from appointments.ports.chat_model import InvalidModelOutputError, ModelUnavailableError
from appointments.services import booking, inbox

log = logging.getLogger(__name__)
NODE = "handoff_summary"
SYSTEM = (
    "Summarise for the company's staff, in two sentences in English, what the client of "
    "this conversation wants and where the assistant got stuck. Do not repeat contact "
    "details, codes or personal identifiers."
)
FIXED_SUMMARY = {
    "not_understood": "The assistant did not understand the client three times.",
    "handoff": "The assistant could not understand the client's request.",
    "max_turns": "The conversation reached the company's turn limit.",
}
INBOX_KIND = {"not_understood": "not_understood", "handoff": "handoff", "max_turns": "handoff"}


class HandoffSummary(BaseModel):
    summary: str = Field(min_length=1, max_length=1000)


async def handoff_summary(state: State, deps: Deps) -> dict[str, Any]:
    reason = str(state.get("handoff_reason") or "handoff")
    company_id = uuid.UUID(state["company_id"])
    session_id = uuid.UUID(state["session_id"])
    async with deps.tenant(state) as conn:
        query = (
            select(Message.role, Message.content)
            .where(Message.session_id == session_id)
            .order_by(Message.created_at, Message.seq)
        )
        lines = [f"{r.role}: {r.content}" for r in await conn.execute(query)]
    if state.get("inbound"):
        lines.append(f"client: {state['inbound']}")
    summary = await _summary(deps, state, "\n".join(lines)) or FIXED_SUMMARY[reason]
    now = deps.clock.now()
    async with deps.tenant(state) as conn:
        await inbox.create_item(
            conn,
            company_id,
            INBOX_KIND[reason],
            summary,
            now,
            client_id=uuid.UUID(state["client_id"]),
            session_id=session_id,
        )
        await booking.release_session_holds(conn, session_id, now, deps.waitlist)
    return {
        "replies": [{"key": "handed_off", "values": {}}],
        "quick_replies": [],
        "slots": [],
        "summary": None,
        "hold_id": None,
        "status": "handed_off",
        "step": "done",
    }


async def _summary(deps: Deps, state: State, transcript: str) -> str | None:
    try:
        model = await deps.models_for(state).for_node(NODE, uuid.UUID(state["company_id"]))
        return (await model.structured(HandoffSummary, SYSTEM, transcript)).summary
    except (ModelUnavailableError, ValidationError, InvalidModelOutputError):
        log.info("handoff summary unavailable", extra={"node": NODE})
        return None
