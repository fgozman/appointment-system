"""T-P8-14: the redaction applied to every model input."""

import uuid

from pydantic import BaseModel

from appointments.conversation.redaction import RedactingModels, redact
from tests.fakes.chat_model import FakeChatModelFactory


def test_T_P8_14_codes_and_secrets_are_masked() -> None:
    text = "ID 1900101123456, code 482913, phone 0721234567, at 10:30 on 2026-03-03, AB"
    masked = redact(text, ["1900101123456", "AB", ""])
    assert "1900101123456" not in masked
    assert "482913" not in masked
    assert "0721234567" in masked  # ten digits: not a code
    assert "10:30" in masked
    assert "AB" in masked  # too short to mask safely


class _Out(BaseModel):
    ok: bool


async def test_T_P8_14_redacting_models_mask_system_and_user() -> None:
    models = FakeChatModelFactory()
    models.escalation.script({"ok": True})
    redacting = RedactingModels(models, ["SECRET-VALUE"])
    model = await redacting.for_node("understand_message", uuid.uuid4(), escalation=True)
    assert await model.structured(_Out, "about SECRET-VALUE", "code 123456") == _Out(ok=True)
    (prompt,) = models.escalation.calls
    assert (prompt.system, prompt.user) == ("about [sensitive]", "code [code]")
