"""`classify_reply` node (SPEC 12.1): free-text reminder replies → confirm / cancel /
reschedule / unclear. The model sees only the reply text."""

import logging
import uuid
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from appointments.ports.chat_model import ChatModelFactory, ModelUnavailableError

log = logging.getLogger(__name__)
NODE = "classify_reply"
SYSTEM = (
    "A client answered an appointment reminder that offered: confirm, cancel or reschedule. "
    "Classify the reply in any language. Use null when the reply does not clearly choose "
    "one of them."
)


class ReplyClassification(BaseModel):
    reply_choice: Literal["confirm", "cancel", "reschedule"] | None
    confidence: float = Field(ge=0, le=1)


async def classify_reply(
    models: ChatModelFactory, company_id: uuid.UUID, text: str
) -> Literal["confirm", "cancel", "reschedule"] | None:
    """None when unclear, when the model is unavailable or its output is invalid."""
    try:
        model = await models.for_node(NODE, company_id)
        result = await model.structured(ReplyClassification, SYSTEM, text)
    except (ModelUnavailableError, ValidationError):
        log.info("reply not classified", extra={"node": NODE})
        return None
    return result.reply_choice
