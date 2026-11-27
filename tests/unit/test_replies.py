"""Flow B 3: reminder replies understood in code, and the `classify_reply` node (T-P5-08)."""

import uuid

import pytest
from pydantic import ValidationError

from appointments.conversation.classify_reply import classify_reply
from appointments.domain.replies import ParsedReply, button_payload, parse_reply
from appointments.ports.chat_model import ModelUnavailableError, UnconfiguredChatModels
from tests.fakes.chat_model import FakeChatModelFactory

COMPANY = uuid.UUID(int=1)


@pytest.mark.parametrize(
    ("text", "payload", "expected"),
    [
        (None, "confirm:APT-222222", ParsedReply("confirm", "APT-222222")),
        (None, "cancel:", ParsedReply("cancel", None)),
        ("2", None, ParsedReply("cancel")),
        ("3!", None, ParsedReply("reschedule")),
        ("maybe", "dance:APT-2", ParsedReply(None, free_text="maybe")),
        ("  ", None, ParsedReply(None, free_text=None)),
    ],
)
def test_T_P5_08_parse_reply(text: str | None, payload: str | None, expected: ParsedReply) -> None:
    assert parse_reply(text, payload) == expected


def test_T_P5_08_button_payload_round_trip() -> None:
    assert parse_reply(None, button_payload("reschedule", "APT-7K3Q9M")) == ParsedReply(
        "reschedule", "APT-7K3Q9M"
    )


async def test_T_P5_08_classify_reply_degrades_to_unclear() -> None:
    models = FakeChatModelFactory()
    models.model.script(
        {"reply_choice": "maybe", "confidence": 0.5},  # invalid structured output
        ModelUnavailableError("down"),
        {"reply_choice": None, "confidence": 0.9},
    )
    assert await classify_reply(models, COMPANY, "hm") is None
    assert await classify_reply(models, COMPANY, "hm") is None
    assert await classify_reply(models, COMPANY, "hm") is None
    assert await classify_reply(UnconfiguredChatModels(), COMPANY, "da") is None


async def test_T_P5_08_fake_model_validates_against_the_schema() -> None:
    from appointments.conversation.classify_reply import ReplyClassification

    model = FakeChatModelFactory().model
    model.script({"reply_choice": "confirm", "confidence": 2})
    with pytest.raises(ValidationError):
        await model.structured(ReplyClassification, "s", "u")


@pytest.mark.parametrize(
    ("text", "payload", "expected"),
    [
        ("1", None, ("accept", None)),
        ("Da!", None, ("accept", None)),
        ("yes", None, ("accept", None)),
        ("accept", None, ("accept", None)),
        ("2", None, ("decline", None)),
        ("nu", None, ("decline", None)),
        ("No.", None, ("decline", None)),
        ("refuz", None, ("decline", None)),
        ("", "accept:3f0c", ("accept", "3f0c")),
        ("x", "decline:3f0c", ("decline", "3f0c")),
        ("what time is it?", None, None),
        ("3", None, None),
        ("", "confirm:APT-222222", None),
    ],
)
def test_T_P8_12_offer_replies(
    text: str, payload: str | None, expected: tuple[str, str | None] | None
) -> None:
    from appointments.domain.replies import parse_offer_reply

    assert parse_offer_reply(text, payload) == expected
