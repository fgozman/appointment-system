"""Reminder replies (Flow B 3): WhatsApp button payloads `<choice>:<reference_code>` and SMS
keywords `1` confirm, `2` cancel, `3` reschedule are understood in code; free text goes to
the `classify_reply` model node."""

from dataclasses import dataclass
from typing import Literal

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
