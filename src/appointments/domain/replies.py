"""Reminder replies (Flow B 3): WhatsApp button payloads `<choice>:<reference_code>` and SMS
keywords `1` confirm, `2` cancel, `3` reschedule are understood in code; free text goes to
the `classify_reply` model node."""

from dataclasses import dataclass
from typing import Literal, cast

ReplyChoice = Literal["confirm", "cancel", "reschedule"]
KEYWORDS: dict[str, ReplyChoice] = {"1": "confirm", "2": "cancel", "3": "reschedule"}
CHOICES: tuple[ReplyChoice, ...] = ("confirm", "cancel", "reschedule")


@dataclass(frozen=True)
class ParsedReply:
    choice: ReplyChoice | None
    reference_code: str | None = None
    free_text: str | None = None  # set when only a model can tell


def button_payload(choice: ReplyChoice, reference_code: str) -> str:
    return f"{choice}:{reference_code}"


def parse_reply(text: str | None, payload: str | None) -> ParsedReply:
    if payload:
        choice, _, reference = payload.partition(":")
        if choice in CHOICES:
            return ParsedReply(choice, reference or None)
    stripped = (text or "").strip().rstrip(".!")
    if stripped in KEYWORDS:
        return ParsedReply(KEYWORDS[stripped])
    return ParsedReply(None, free_text=stripped or None)


# --- Waitlist offer replies (Flow D 5-6 over WhatsApp/SMS, Phase 8) ---------------------------

OfferChoice = Literal["accept", "decline"]
OFFER_WORDS: dict[str, OfferChoice] = {
    "1": "accept",
    "da": "accept",
    "yes": "accept",
    "accept": "accept",
    "accepted": "accept",
    "accept offer": "accept",
    "2": "decline",
    "nu": "decline",
    "no": "decline",
    "decline": "decline",
    "refuz": "decline",
}


def offer_button_payload(choice: OfferChoice, offer_id: str) -> str:
    return f"{choice}:{offer_id}"


def parse_offer_reply(
    text: str | None, payload: str | None
) -> tuple[OfferChoice, str | None] | None:
    """`(choice, offer id from the button or None)`, or None when it is not an answer."""
    if payload:
        choice, _, offer_id = payload.partition(":")
        if choice in ("accept", "decline"):
            return cast(OfferChoice, choice), offer_id or None
        return None
    word = (text or "").strip().rstrip(".!").lower()
    found = OFFER_WORDS.get(word)
    return None if found is None else (found, None)
