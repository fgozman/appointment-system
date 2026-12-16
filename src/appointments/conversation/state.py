"""Conversation state, checkpointed per session thread (SPEC 12.1). Values are JSON-friendly
(ids and times as strings) so any checkpointer can store them.

`Reply` and `QuickReply` carry a text key and values; `write_reply` renders them in the
session language. Fields under "this turn" are reset by every turn's input.
"""

from typing import Any, NotRequired, TypedDict


class Reply(TypedDict):
    key: str
    values: dict[str, str]


class QuickReply(TypedDict):
    id: str
    key: str
    values: dict[str, str]
    group: NotRequired[str]  # shown once above its run of quick replies (a slot's resource)


class Prompt(TypedDict, total=False):
    """What the client is being asked: repeated after an FAQ answer (Flow A4) and after an
    unrecognised answer."""

    replies: list[Reply]
    quick_replies: list[QuickReply]
    slots: list[dict[str, Any]]
    fee: dict[str, str] | None
    summary: dict[str, Any] | None


class State(TypedDict, total=False):
    # Session (set at start)
    company_id: str
    session_id: str
    client_id: str
    channel: str
    language: str
    language_fixed: bool  # given at session start: never re-detected
    company_languages: dict[str, Any]  # {default, supported, pivot} (BR-13)
    status: str  # open, closed, handed_off
    verified: bool  # BR-07: the client proved the contact (client token, own phone)
    # Catalogue for this turn (loaded by the session service)
    services: list[dict[str, str]]
    field_keys: list[str]  # non-sensitive booking field keys of the active services
    # Booking in progress
    step: str
    service_id: str | None
    service_candidates: list[str]
    resource_id: str | None
    resource_chosen: bool
    range_from: str | None
    range_to: str | None
    wanted_start: str | None  # a clock time the client typed: that slot is held directly
    party_size: int | None
    booking_data: dict[str, Any]
    sensitive_keys: list[str]  # booking fields never shown to a model
    asking_field: str | None
    asking_sensitive: bool
    slot_options: dict[str, dict[str, Any]]
    hold_id: str | None
    hold_start: str | None
    existing_checked: list[str]  # services whose active appointment was shown (A7)
    rescheduling: str | None  # the appointment being moved (A7 → Flow C)
    prompt: Prompt
    unrecognised: int
    # This turn
    event: str | None  # "start" for the greeting
    inbound: str | None
    quick_reply: str | None
    understanding: dict[str, Any] | None
    escalation_failed: bool
    service_unmatched: bool
    handoff_reason: str | None  # not_understood, handoff, max_turns
    replies: list[Reply]
    quick_replies: list[QuickReply]
    slots: list[dict[str, Any]]
    fee: dict[str, str] | None
    summary: dict[str, Any] | None
    appointment: dict[str, Any] | None
    texts: list[str]
    labels: list[dict[str, str]]


def repeat_prompt(state: State, lead: Reply) -> dict[str, Any]:
    """The turn's output: `lead`, then the pending prompt again (which stays pending)."""
    prompt = state.get("prompt") or {}
    return {
        "replies": [lead, *prompt.get("replies", [])],
        "quick_replies": prompt.get("quick_replies", []),
        "slots": prompt.get("slots", []),
        "fee": prompt.get("fee"),
        "summary": prompt.get("summary"),
    }


def turn_input(**values: Any) -> dict[str, Any]:
    """A turn's input: the per-turn fields reset, then `values`."""
    return {
        "event": None,
        "inbound": None,
        "quick_reply": None,
        "understanding": None,
        "escalation_failed": False,
        "service_unmatched": False,
        "handoff_reason": None,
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
