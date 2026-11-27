"""Language nodes (SPEC 12.1, BR-13).

`detect_language`: code (lingua) first; only very short text the detector is unsure of goes
to the small `detect_language_fallback` model. A language outside `supported_languages`
(when set) becomes the company default. A language given at session start stays.

`translate_pivot`: a language in `pivot_languages` is translated to English before
`understand_message`, and the English replies back after `write_reply` rendered them.
Languages without built-in texts (and not pivot) are written by the `write_reply` model.
A failed translation leaves the text as it is (the client's text in, English out).
"""

import logging
import uuid
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from appointments.conversation import texts
from appointments.conversation.deps import Deps
from appointments.conversation.state import State
from appointments.ports.chat_model import (
    ChatModelFactory,
    InvalidModelOutputError,
    ModelUnavailableError,
)

log = logging.getLogger(__name__)
CONFIDENT = 0.5
SHORT_WORDS = 3
DETECT_SYSTEM = (
    "Which language is this short message from a client written in? Answer with its "
    "ISO 639-1 code, or null if you cannot tell."
)
TRANSLATE_SYSTEM = (
    "Translate each text of the list from {source} to {target}. Keep names, times, codes "
    "and numbers unchanged. Return the same number of texts in the same order."
)
WRITE_SYSTEM = (
    "You write a booking assistant's replies to a client in the language {target}. Render "
    "each English text of the list faithfully in {target}; keep names, times, codes and "
    "numbers unchanged. Return the same number of texts in the same order."
)
# Quick replies naming a service, resource or slot keep their names.
UNTRANSLATED_LABELS = frozenset({"label_name", "label_slot"})


class DetectedLanguage(BaseModel):
    language: str | None = Field(default=None, pattern=r"^[a-z]{2,3}$")


class Translations(BaseModel):
    texts: list[str]


def _company(state: State) -> dict[str, Any]:
    return state.get("company_languages") or {}


async def detect_language(state: State, deps: Deps) -> dict[str, Any]:
    if state.get("language_fixed"):
        return {}
    text = str(state.get("inbound") or "")
    language, confidence = deps.detector.detect(text)
    if confidence < CONFIDENT:
        language = None
        if len(text.split()) < SHORT_WORDS:
            language = await _ask_model(state, deps.models_for(state), text)
    if language is None:
        return {}
    supported = _company(state).get("supported", [])
    if supported and language not in supported:
        language = _company(state).get("default") or state.get("language")
    return {"language": language}


async def _ask_model(state: State, models: ChatModelFactory, text: str) -> str | None:
    try:
        model = await models.for_node("detect_language_fallback", _id(state))
        return (await model.structured(DetectedLanguage, DETECT_SYSTEM, text)).language
    except (ModelUnavailableError, ValidationError, InvalidModelOutputError):
        log.info("language not detected", extra={"node": "detect_language_fallback"})
        return None


def is_pivot(state: State) -> bool:
    return state.get("language") in _company(state).get("pivot", [])


async def translate_in(state: State, deps: Deps) -> dict[str, Any]:
    """The client's text in English for the nodes after it (`understand_message` …)."""
    text = str(state.get("inbound") or "")
    source = str(state.get("language"))
    translated = await translate(
        deps.models_for(state),
        _id(state),
        "translate_pivot",
        [text],
        TRANSLATE_SYSTEM,
        source,
        "English",
    )
    return {"inbound": translated[0]} if translated else {}


async def localise(
    state: State, deps: Deps, rendered: list[str], labels: list[dict[str, str]]
) -> tuple[list[str], list[dict[str, str]]]:
    """English replies (and translatable labels) in the session language, else unchanged."""
    language = str(state.get("language"))
    if is_pivot(state):
        node, system = "translate_pivot", TRANSLATE_SYSTEM
    elif not texts.has_texts(language):
        node, system = "write_reply", WRITE_SYSTEM
    else:
        return rendered, labels
    keys = {q["id"]: q["key"] for q in state.get("quick_replies", [])}
    movable = [i for i, q in enumerate(labels) if keys.get(q["id"]) not in UNTRANSLATED_LABELS]
    batch = rendered + [labels[i]["label"] for i in movable]
    translated = await translate(
        deps.models_for(state), _id(state), node, batch, system, "English", language
    )
    if translated is None:
        return rendered, labels
    labels = [dict(q) for q in labels]
    for i, text in zip(movable, translated[len(rendered) :], strict=True):
        labels[i]["label"] = text
    return translated[: len(rendered)], labels


async def translate(
    models: ChatModelFactory,
    company_id: uuid.UUID,
    node: str,
    batch: list[str],
    system: str,
    source: str,
    target: str,
) -> list[str] | None:
    """None when the model is unavailable or answers with another number of texts."""
    if not batch:
        return batch
    numbered = "\n".join(f"{n}. {t}" for n, t in enumerate(batch, start=1))
    try:
        model = await models.for_node(node, company_id)
        result = await model.structured(
            Translations, system.format(source=source, target=target), numbered
        )
    except (ModelUnavailableError, ValidationError, InvalidModelOutputError):
        log.info("translation unavailable", extra={"node": node})
        return None
    if len(result.texts) != len(batch):
        log.info("translation incomplete", extra={"node": node})
        return None
    return result.texts


def _id(state: State) -> uuid.UUID:
    return uuid.UUID(state["company_id"])
