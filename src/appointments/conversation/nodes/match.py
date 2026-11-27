"""Service matching inside `resolve_and_match` (SPEC 12.1): fuzzy names first; when nothing
matches, the small `match_service_fallback` model picks from the numbered list (or none)."""

import logging
import uuid

from pydantic import BaseModel, ValidationError

from appointments.conversation.matching import Named, fuzzy_match
from appointments.ports.chat_model import (
    ChatModelFactory,
    InvalidModelOutputError,
    ModelUnavailableError,
)

log = logging.getLogger(__name__)
NODE = "match_service_fallback"
SYSTEM = (
    "A client named a service of a company, possibly in another language or with other "
    "words. Pick the number of the service they mean from this list, or null if none "
    "fits:\n{services}"
)


class ServicePick(BaseModel):
    index: int | None


async def match_service(
    text: str, services: list[Named], company_id: uuid.UUID, models: ChatModelFactory
) -> list[Named]:
    found = fuzzy_match(text, services)
    if found or not services:
        return found
    listed = "\n".join(f"{n}. {s.name}" for n, s in enumerate(services, start=1))
    try:
        model = await models.for_node(NODE, company_id)
        pick = await model.structured(ServicePick, SYSTEM.format(services=listed), text)
    except (ModelUnavailableError, ValidationError, InvalidModelOutputError):
        log.info("service fallback unavailable", extra={"node": NODE})
        return []
    if pick.index is None or not 1 <= pick.index <= len(services):
        return []
    return [services[pick.index - 1]]
