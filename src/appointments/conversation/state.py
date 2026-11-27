"""Conversation state, checkpointed per session thread (SPEC 12.1). Values are JSON-friendly
(ids and times as strings) so any checkpointer can store them.

`Reply` and `QuickReply` carry a text key and values; `write_reply` renders them in the
session language. Fields under "this turn" are reset by every turn's input.
"""

from typing import Any, TypedDict


class Reply(TypedDict):
    key: str
    values: dict[str, str]


class QuickReply(TypedDict):
    id: str
    key: str
    values: dict[str, str]


class Prompt(TypedDict, total=False):
    """What the client is being asked: repeated after an FAQ answer (Flow A4)."""

    replies: list[Reply]
    quick_replies: list[QuickReply]
    slots: list[dict[str, Any]]
    summary: dict[str, Any] | None


class State(TypedDict, total=False):
    # Session (set at start)
    company_id: str
    session_id: str
    client_id: str
    channel: str
    language: str
    status: str  # open, closed, handed_off
    # Catalogue for this turn (loaded by the session service)
    services: list[dict[str, str]]
    # Booking in progress
    step: str
    service_id: str | None
    service_candidates: list[str]
    resource_id: str | None
    resource_chosen: bool
    range_from: str | None
    range_to: str | None
    party_size: int | None
    booking_data: dict[str, Any]
    asking_field: str | None
    asking_sensitive: bool
    slot_options: dict[str, dict[str, Any]]
    hold_id: str | None
    hold_start: str | None
    prompt: Prompt
    unrecognised: int
    # This turn
    event: str | None  # "start" for the greeting
    inbound: str | None
    quick_reply: str | None
    understanding: dict[str, Any] | None
    escalation_failed: bool
    service_unmatched: bool
    replies: list[Reply]
    quick_replies: list[QuickReply]
    slots: list[dict[str, Any]]
    fee: dict[str, str] | None
    summary: dict[str, Any] | None
    appointment: dict[str, Any] | None
    texts: list[str]
    labels: list[dict[str, str]]


def turn_input(**values: Any) -> dict[str, Any]:
    """A turn's input: the per-turn fields reset, then `values`."""
    return {
        "event": None,
        "inbound": None,
        "quick_reply": None,
        "understanding": None,
        "escalation_failed": False,
        "service_unmatched": False,
        "replies": [],
        "quick_replies": [],
        "slots": [],
        "fee": None,
        "summary": None,
        "appointment": None,
        "texts": [],
        "labels": [],
        **values,
    }
