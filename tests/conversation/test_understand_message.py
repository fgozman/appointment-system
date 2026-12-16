"""T-P8-02: `understand_message` (SPEC 12.1, 12.2): structured output validated; invalid once →
retry with the validation error; invalid twice → the escalation model."""

import uuid
from typing import Any

from appointments.conversation.nodes.understand import Understanding, understand_message
from appointments.ports.chat_model import InvalidModelOutputError, ModelUnavailableError
from tests.fakes.chat_model import FakeChatModelFactory

COMPANY = uuid.uuid4()
VALID: dict[str, Any] = {
    "intent": "book",
    "service_text": "cardiologie",
    "resource_text": None,
    "date_phrase": "mâine",
    "part_of_day": "afternoon",
    "party_size": None,
    "booking_fields": {},
    "reference_code": None,
    "reply_choice": None,
    "confidence": 0.9,
}


def _state(text: str = "cardiologie mâine după-amiază") -> dict[str, object]:
    services = [{"id": str(COMPANY), "name": "Cardiologie"}]
    return {"company_id": str(COMPANY), "inbound": text, "services": services}


async def test_T_P8_02_valid_output_is_parsed() -> None:
    models = FakeChatModelFactory()
    models.model.script(VALID)

    update = await understand_message(_state(), models)

    assert Understanding.model_validate(update["understanding"]).service_text == "cardiologie"
    assert models.calls == [("understand_message", COMPANY)]
    prompt = models.model.calls[0]
    assert "cardiologie mâine după-amiază" in prompt.user
    assert "Cardiologie" in prompt.system


async def test_T_P8_02_invalid_once_retries_with_the_validation_error() -> None:
    models = FakeChatModelFactory()
    models.model.script({**VALID, "intent": "buy"}, VALID)

    update = await understand_message(_state(), models)

    assert update["understanding"]["intent"] == "book"
    first, retry = models.model.calls
    assert "intent" in retry.user
    assert "invalid" in retry.user.lower()
    assert retry.user.startswith(first.user)
    assert "buy" not in retry.user  # the error never echoes the rejected input


async def test_T_P8_02_invalid_twice_uses_the_escalation_model() -> None:
    models = FakeChatModelFactory()
    models.model.script({"intent": "book"}, InvalidModelOutputError("not json"))
    models.escalation.script(VALID)

    update = await understand_message(_state(), models)

    assert update["understanding"]["intent"] == "book"
    assert len(models.model.calls) == 2
    assert len(models.escalation.calls) == 1
    assert ("understand_message:escalation", COMPANY) in models.calls
    assert update.get("escalation_failed") is not True


async def test_T_P8_02_escalation_failing_too_marks_the_turn_for_handoff() -> None:
    models = FakeChatModelFactory()
    models.model.script({"intent": "book"}, {"intent": "book"})
    models.escalation.script({"intent": "book"})

    update = await understand_message(_state(), models)

    assert update["understanding"] is None
    assert update["escalation_failed"] is True


async def test_T_P8_02_unavailable_model_goes_straight_to_escalation() -> None:
    models = FakeChatModelFactory()
    models.model.script(ModelUnavailableError("down"))
    models.escalation.script(VALID)

    update = await understand_message(_state(), models)

    assert update["understanding"]["intent"] == "book"
    assert len(models.model.calls) == 1


async def test_T_P8_02_waitlist_answers_are_reply_choices() -> None:
    models = FakeChatModelFactory()
    models.model.script(
        {**VALID, "intent": "other", "reply_choice": "join_waitlist"},
        {**VALID, "intent": "other", "reply_choice": "decline"},
    )

    joined = await understand_message(_state("O sa astept"), models)
    declined = await understand_message(_state("Nu, mulțumesc"), models)

    assert joined["understanding"]["reply_choice"] == "join_waitlist"
    assert declined["understanding"]["reply_choice"] == "decline"
    assert "join_waitlist" in models.model.calls[0].system
