"""T-P8-13 (BR-13): the client's language is detected and answered in; pivot languages are
translated through English in and out; unsupported languages get the company default."""

from typing import Any

import pytest
from sqlalchemy import text

from tests.api.booking import Desk, desk
from tests.api.conversation import Chat, chat, text_of, understood
from tests.fakes.language import FakeLanguageDetector

__all__ = ["chat", "desk"]

RO = "vreau o programare la cardiologie mâine"
UK = "хочу записатися до кардіолога завтра"


async def _company(desk: Desk, **values: Any) -> None:
    sets = ", ".join(f"{k} = :{k}" for k in values)
    await desk.conn.execute(
        text(f"UPDATE companies SET {sets} WHERE id = :c"), {**values, "c": desk.tenant.company_id}
    )


async def _language(desk: Desk, chat: Chat) -> tuple[str, str]:
    row = (
        await desk.conn.execute(
            text(
                "SELECT s.language AS session, c.language AS client FROM sessions s "
                "JOIN clients c ON c.id = s.client_id WHERE s.id = :s"
            ),
            {"s": chat.session_id},
        )
    ).one()
    return row.session, row.client


@pytest.fixture
def languages(app_overrides: Any) -> FakeLanguageDetector:
    detector = app_overrides.language_detector
    assert isinstance(detector, FakeLanguageDetector)
    return detector


async def test_T_P8_13_romanian_in_romanian_out(
    chat: Chat, desk: Desk, languages: FakeLanguageDetector
) -> None:
    await _company(desk, default_language="en")
    languages.table[RO] = ("ro", 0.98)
    greeting = await chat.start()
    assert "How can I help" in text_of(greeting)  # company default before the client wrote

    found = await chat.say(RO, understood(service_text="cardiologie", date_phrase="mâine"))

    assert "Ore libere pentru" in text_of(found)
    assert found["session"]["language"] == "ro"
    assert await _language(desk, chat) == ("ro", "ro")
    assert "translate_pivot" not in chat.models.nodes
    assert "write_reply" not in chat.models.nodes


async def test_T_P8_13_a_requested_language_is_kept(
    chat: Chat, languages: FakeLanguageDetector
) -> None:
    languages.table["cardio please"] = ("en", 0.99)
    await chat.start(language="ro")
    found = await chat.say("cardio please", understood(service_text="cardio"))
    assert "Ore libere pentru" in text_of(found)
    assert languages.calls == []


async def test_T_P8_13_pivot_language_is_translated_in_and_out(
    chat: Chat, desk: Desk, languages: FakeLanguageDetector
) -> None:
    await _company(desk, pivot_languages=["uk"])
    languages.table[UK] = ("uk", 0.95)
    await chat.start()
    pivot = chat.models.for_node_model("translate_pivot")
    pivot.script({"texts": ["I want cardiology tomorrow"]})
    chat.models.for_node_model("understand_message").script(
        understood(service_text="cardiology", date_phrase="tomorrow")
    )
    # The reply and the next-day label; slot labels stay as they are.
    pivot.script({"texts": ["UK: вільні години", "UK: наступний день"]})

    found = await chat.send(text=UK)

    understand = chat.models.nodes["understand_message"].calls[0]
    assert understand.user == "I want cardiology tomorrow"
    into, out = pivot.calls
    assert UK in into.user
    assert "uk" in into.system
    assert "English" in into.system
    assert "Free times for" in out.user
    assert text_of(found) == "UK: вільні години"
    assert "Next free day" in out.user
    assert found["quick_replies"][-1]["label"] == "UK: наступний день"
    assert found["session"]["language"] == "uk"


async def test_T_P8_13_failed_pivot_translation_falls_back_to_english(
    chat: Chat, desk: Desk, languages: FakeLanguageDetector
) -> None:
    await _company(desk, pivot_languages=["uk"])
    languages.table[UK] = ("uk", 0.95)
    await chat.start()
    chat.models.unavailable.add("translate_pivot")
    found = await chat.say(UK, understood(service_text="cardiology"))
    assert "Free times for" in text_of(found)
    assert chat.models.nodes["understand_message"].calls[0].user == UK


async def test_T_P8_13_short_text_asks_the_fallback_model(
    chat: Chat, desk: Desk, languages: FakeLanguageDetector
) -> None:
    await _company(desk, default_language="en")
    await chat.start()
    chat.models.for_node_model("detect_language_fallback").script({"language": "ro"})
    found = await chat.say("cardio da", understood(service_text="cardio"))
    assert "Ore libere pentru" in text_of(found)
    assert chat.models.nodes["detect_language_fallback"].calls[0].user == "cardio da"


async def test_T_P8_13_unsupported_language_gets_the_company_default(
    chat: Chat, desk: Desk, languages: FakeLanguageDetector
) -> None:
    await _company(desk, default_language="ro", supported_languages=["ro", "en"])
    languages.table["ich möchte einen Termin beim Kardiologen"] = ("de", 0.99)
    await chat.start()
    found = await chat.say(
        "ich möchte einen Termin beim Kardiologen", understood(service_text="Kardiologe")
    )
    assert found["session"]["language"] == "ro"
    assert "Ore libere pentru" in text_of(found)


async def test_T_P8_13_language_without_built_in_texts_is_written_by_the_model(
    chat: Chat, desk: Desk, languages: FakeLanguageDetector
) -> None:
    await _company(desk, default_language="en")
    languages.table["je voudrais un rendez-vous en cardiologie"] = ("fr", 0.97)
    await chat.start()
    writer = chat.models.for_node_model("write_reply")
    writer.script({"texts": ["Créneaux libres", "Jour libre suivant"]})
    found = await chat.say(
        "je voudrais un rendez-vous en cardiologie", understood(service_text="cardiologie")
    )
    assert text_of(found) == "Créneaux libres"
    assert found["quick_replies"][-1]["label"] == "Jour libre suivant"
    assert "fr" in writer.calls[0].system
