"""T-P8-04: services matched by fuzzy name in Romanian and English; ambiguity → a list; no
match → the `match_service_fallback` model picks from the list (or nothing)."""

import uuid

import pytest

from appointments.conversation.matching import Named, fuzzy_match
from appointments.conversation.nodes.match import match_service
from tests.fakes.chat_model import FakeChatModelFactory

CARDIO, ORL, URO, BLOOD = (
    Named(uuid.uuid4(), name)
    for name in (
        "Consultație cardiologie",
        "Consultație ORL",
        "Consultație urologie",
        "Analize sânge",
    )
)
SERVICES = [CARDIO, ORL, URO, BLOOD]
COMPANY = uuid.uuid4()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cardiologie", CARDIO),
        ("Cardiology", CARDIO),
        ("cardio", CARDIO),
        ("o programare la cardiolog", CARDIO),
        ("ORL", ORL),
        ("urology consult", URO),
        ("consultație urologie", URO),
        ("analize de sange", BLOOD),
        ("blood tests", None),
    ],
)
def test_T_P8_04_fuzzy_name_in_romanian_and_english(text: str, expected: Named | None) -> None:
    found = fuzzy_match(text, SERVICES)
    if expected is None:
        assert found == []
    else:
        assert found == [expected]


@pytest.mark.parametrize("text", ["consultatie", "consultation", "o consultație"])
def test_T_P8_04_ambiguous_text_lists_the_candidates(text: str) -> None:
    assert fuzzy_match(text, SERVICES) == [CARDIO, ORL, URO]


async def test_T_P8_04_fuzzy_match_needs_no_model() -> None:
    models = FakeChatModelFactory()
    assert await match_service("cardiology", SERVICES, COMPANY, models) == [CARDIO]
    assert models.calls == []


async def test_T_P8_04_no_fuzzy_match_asks_the_fallback_model() -> None:
    models = FakeChatModelFactory()
    models.for_node_model("match_service_fallback").script({"index": 4})

    assert await match_service("blood tests", SERVICES, COMPANY, models) == [BLOOD]
    prompt = models.nodes["match_service_fallback"].calls[0]
    assert "4. Analize sânge" in prompt.system
    assert prompt.user == "blood tests"


@pytest.mark.parametrize("answer", [{"index": None}, {"index": 9}, {"index": "x"}])
async def test_T_P8_04_fallback_without_a_valid_pick_matches_nothing(
    answer: dict[str, object],
) -> None:
    models = FakeChatModelFactory()
    models.for_node_model("match_service_fallback").script(answer)
    assert await match_service("pizza", SERVICES, COMPANY, models) == []


async def test_T_P8_04_fallback_unavailable_matches_nothing() -> None:
    models = FakeChatModelFactory()
    models.unavailable.add("match_service_fallback")
    assert await match_service("pizza", SERVICES, COMPANY, models) == []
