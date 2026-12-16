"""`understand_message` (SPEC 12.1, 12.2): the client's message → validated structured output.

Invalid output is retried once with the validation error appended; still invalid (or the
model unavailable) → the escalation model; that failing too marks the turn
`escalation_failed` (handoff, Flow A5). The model sees the message, the company's service
names and the non-sensitive booking field keys, never sensitive values or codes.
"""

import logging
import uuid
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from appointments.ports.chat_model import (
    ChatModel,
    ChatModelFactory,
    InvalidModelOutputError,
    ModelUnavailableError,
)

log = logging.getLogger(__name__)
NODE = "understand_message"
Intent = Literal["book", "cancel", "reschedule", "question", "reminder_reply", "other"]
ReplyChoice = Literal["confirm", "cancel", "reschedule", "join_waitlist", "decline"]
SYSTEM = """You read one message a client sent to a company that takes appointments.
Extract, without inventing anything:
- intent: book, cancel, reschedule, question, reminder_reply or other;
- service_text / resource_text: the service or person/resource the client names, as written;
- date_phrase: the day as written (e.g. "mâine", "next Friday", "12.03"), without the part
  of day or the clock time;
- part_of_day: morning, afternoon or evening if said;
- time: the clock time if said, as HH:MM on a 24-hour clock (e.g. "la 2 și jumătate
  după-amiaza" → "14:30");
- party_size: number of people if said;
- booking_fields: values for these keys if given: {fields};
- reference_code: an appointment reference like APT-XXXXXX;
- reply_choice: confirm, cancel or reschedule when answering a reminder or a booking
  summary; join_waitlist when the client would rather wait for a time to free up or asks
  for the waitlist (e.g. "o să aștept", "I'll wait"); decline when the client turns down
  what was offered (e.g. "nu, mulțumesc", "no thanks");
- confidence: 0 to 1.
Use null for anything not in the message. The message may be in any language.
The company's services: {services}."""


class Understanding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: Intent
    service_text: str | None = None
    resource_text: str | None = None
    date_phrase: str | None = None
    part_of_day: Literal["morning", "afternoon", "evening"] | None = None
    time: Annotated[str, Field(pattern=r"^([01]?\d|2[0-3]):[0-5]\d$")] | None = None
    party_size: Annotated[int, Field(ge=1, le=1000)] | None = None
    booking_fields: dict[str, str] = Field(default_factory=dict)
    reference_code: str | None = None
    reply_choice: ReplyChoice | None = None
    confidence: float = Field(ge=0, le=1)


def _error_text(error: Exception) -> str:
    """Locations and messages only: the rejected values are never repeated."""
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'output'}: {e['msg']}"
            for e in error.errors(include_input=False, include_url=False)
        )
    return str(error)


async def _ask(model: ChatModel, system: str, user: str) -> Understanding:
    return await model.structured(Understanding, system, user)


async def understand_message(state: Mapping[str, Any], models: ChatModelFactory) -> dict[str, Any]:
    company_id = uuid.UUID(state["company_id"])
    system = SYSTEM.format(
        services=", ".join(s["name"] for s in state.get("services", [])) or "none",
        fields=", ".join(state.get("field_keys", [])) or "none",
    )
    user = str(state["inbound"])
    try:
        model = await models.for_node(NODE, company_id)
        for attempt in range(2):
            try:
                return {"understanding": (await _ask(model, system, user)).model_dump()}
            except (ValidationError, InvalidModelOutputError) as error:
                if attempt == 0:
                    user = (
                        f"{user}\n\nYour previous answer was invalid: {_error_text(error)}. "
                        "Answer again, following the schema exactly."
                    )
    except ModelUnavailableError:
        log.info("understand_message unavailable, escalating", extra={"node": NODE})
    return await _escalate(models, company_id, system, user)


async def _escalate(
    models: ChatModelFactory, company_id: uuid.UUID, system: str, user: str
) -> dict[str, Any]:
    try:
        model = await models.for_node(NODE, company_id, escalation=True)
        return {"understanding": (await _ask(model, system, user)).model_dump()}
    except (ModelUnavailableError, ValidationError, InvalidModelOutputError):
        log.info("escalation failed", extra={"node": NODE})
        return {"understanding": None, "escalation_failed": True}
