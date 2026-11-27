"""T-P8-13: language node edge cases (unit, fakes only)."""

import uuid
from datetime import UTC, datetime
from typing import Any

from appointments.conversation.deps import Deps
from appointments.conversation.nodes.language import detect_language, localise, translate
from appointments.services.notices import Notices
from tests.fakes.chat_model import FakeChatModelFactory
from tests.fakes.clock import FakeClock
from tests.fakes.language import FakeLanguageDetector
from tests.fakes.random import FakeRandomSource
from tests.fakes.waitlist import RecordingWaitlist

COMPANY = str(uuid.uuid4())


def _deps(models: FakeChatModelFactory, detector: FakeLanguageDetector) -> Deps:
    return Deps(
        None,  # type: ignore[arg-type]  # language nodes never touch the database
        FakeClock(datetime(2026, 3, 2, tzinfo=UTC)),
        FakeRandomSource(seed=1),
        Notices("https://api.example.eu"),
        RecordingWaitlist(),
        models,
        detector,
    )


def _state(**values: Any) -> Any:
    return {"company_id": COMPANY, "language": "en", "company_languages": {}, **values}


async def test_T_P8_13_unsure_long_text_keeps_the_language() -> None:
    models = FakeChatModelFactory()
    deps = _deps(models, FakeLanguageDetector({"a b c d": ("de", 0.2)}))
    assert await detect_language(_state(inbound="a b c d"), deps) == {}
    assert models.calls == []


async def test_T_P8_13_short_text_without_a_model_keeps_the_language() -> None:
    models = FakeChatModelFactory()
    models.unavailable.add("detect_language_fallback")
    assert await detect_language(_state(inbound="da"), _deps(models, FakeLanguageDetector())) == {}


async def test_T_P8_13_incomplete_translation_is_not_used() -> None:
    models = FakeChatModelFactory()
    models.for_node_model("translate_pivot").script({"texts": ["one"]})
    found = await translate(
        models, uuid.UUID(COMPANY), "translate_pivot", ["a", "b"], "{source}{target}", "en", "uk"
    )
    assert found is None
    assert await translate(models, uuid.UUID(COMPANY), "x", [], "", "en", "uk") == []


async def test_T_P8_13_labels_are_translated_except_names() -> None:
    models = FakeChatModelFactory()
    models.for_node_model("translate_pivot").script({"texts": ["Sure?", "Yes!"]})
    state = _state(
        language="uk",
        company_languages={"pivot": ["uk"]},
        quick_replies=[
            {"id": "confirm", "key": "label_confirm", "values": {}},
            {"id": "service:1", "key": "label_name", "values": {"name": "ORL"}},
        ],
    )
    texts, labels = await localise(
        state,
        _deps(models, FakeLanguageDetector()),
        ["Confirm?"],
        [{"id": "confirm", "label": "Confirm"}, {"id": "service:1", "label": "ORL"}],
    )
    assert texts == ["Sure?"]
    assert labels == [{"id": "confirm", "label": "Yes!"}, {"id": "service:1", "label": "ORL"}]
