"""T-P8-17 (CI part): the evaluation datasets and harness. The real model runs are opt-in
(`-m eval`, `test_models.py`)."""

from collections import Counter

import httpx
import pytest
import respx
from pydantic import BaseModel

from appointments.adapters.chat_models import Usage
from tests.eval.harness import (
    NODES,
    Case,
    Price,
    eval_models,
    evaluate,
    load_cases,
    parse_models,
    skip_unless_credentials,
)
from tests.fakes.chat_model import FakeChatModel


@pytest.mark.parametrize("node", NODES)
def test_T_P8_17_at_least_50_cases_per_language(node: str) -> None:
    cases = load_cases(node)
    counts = Counter(c.language for c in cases)
    assert counts["ro"] >= 50
    assert counts["en"] >= 50
    assert len({(c.language, c.text) for c in cases}) == len(cases)  # no duplicates


class _CountingModel(FakeChatModel):
    """A fake that reports token usage like `LangChainChatModel`."""

    def __init__(self) -> None:
        super().__init__()
        self.usage = Usage()

    async def structured[T: BaseModel](self, schema: type[T], system: str, user: str) -> T:
        self.usage.calls += 1
        self.usage.input_tokens += 100
        self.usage.output_tokens += 10
        return await super().structured(schema, system, user)


async def test_T_P8_17_harness_reports_accuracy_tokens_and_cost() -> None:
    cases = [
        Case("ro", "confirm", "confirm"),
        Case("ro", "nu pot veni", "cancel"),
        Case("en", "yes", "confirm"),
        Case("en", "what?", None),
    ]
    model = _CountingModel()
    model.script(
        {"reply_choice": "confirm", "confidence": 1},
        {"reply_choice": "reschedule", "confidence": 0.6},  # wrong
        {"reply_choice": "confirm", "confidence": 1},
        {"reply_choice": None, "confidence": 0.2},
    )

    report = await evaluate("classify_reply", cases, model, "anthropic:test", Price(3.0, 15.0))

    assert report.accuracy == {"ro": 0.5, "en": 1.0, "all": 0.75}
    assert (report.input_tokens, report.output_tokens) == (400, 40)
    assert report.cost == pytest.approx(400 * 3.0 / 1e6 + 40 * 15.0 / 1e6)
    assert report.failures == [("ro", "nu pot veni", "cancel", "reschedule")]


async def test_T_P8_17_understand_cases_check_intent_and_part_of_day() -> None:
    cases = [
        Case("en", "tomorrow afternoon please", {"intent": "book", "part_of_day": "afternoon"}),
        Case("en", "where do I park", {"intent": "question"}),
    ]
    model = _CountingModel()
    model.script(
        {"intent": "book", "part_of_day": "morning", "confidence": 0.9},  # wrong part
        {"intent": "question", "confidence": 0.9},
    )
    report = await evaluate("understand_message", cases, model, "m", None)
    assert report.accuracy["all"] == 0.5
    assert report.cost is None  # unknown price


def test_T_P8_17_models_to_evaluate_come_from_the_environment() -> None:
    assert parse_models("anthropic:claude-haiku-5-5, ollama:llama3.1@http://o:11434") == [
        ("anthropic", "claude-haiku-5-5", None),
        ("ollama", "llama3.1", "http://o:11434"),
    ]


@pytest.mark.parametrize(
    ("provider", "names"),
    [
        ("anthropic", ["ANTHROPIC_API_KEY"]),
        ("openai_compatible", ["OPENAI_API_KEY"]),
        ("bedrock", ["AWS_REGION"]),
        ("vertex", ["GOOGLE_CLOUD_PROJECT"]),
    ],
)
def test_T_P8_17_missing_credentials_skip_and_name_the_variables(
    provider: str, names: list[str]
) -> None:
    with pytest.raises(pytest.skip.Exception) as skipped:  # the autouse fixture cleared them
        skip_unless_credentials(provider)
    assert provider in str(skipped.value)
    assert all(name in str(skipped.value) for name in names)


def test_T_P8_17_present_credentials_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    skip_unless_credentials("anthropic")  # no skip


def test_T_P8_17_blank_credential_counts_as_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", " ")
    with pytest.raises(pytest.skip.Exception):
        skip_unless_credentials("openai_compatible")


def test_T_P8_17_skip_recommends_anthropic_openai_google_or_local() -> None:
    with pytest.raises(pytest.skip.Exception) as skipped:
        skip_unless_credentials("anthropic")
    message = str(skipped.value)
    for example in (
        "anthropic:claude-haiku-5-5",
        "openai_compatible:<model>",
        "vertex:<model>",
        "ollama:llama3.1@http://localhost:11434",
    ):
        assert example in message
    ready = [line.split(":")[0].strip() for line in message.splitlines() if "[ready]" in line]
    assert ready == []  # no credentials set; Ollama has none to set, so never [ready]


def test_T_P8_17_skip_marks_the_providers_that_are_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p")  # no EVAL_VERTEX_MODEL: not ready
    monkeypatch.setenv("EVAL_OPENAI_MODEL", "o1")
    with pytest.raises(pytest.skip.Exception) as skipped:
        skip_unless_credentials("anthropic")
    lines = str(skipped.value).splitlines()
    ready = [line.split(":")[0].strip() for line in lines if "[ready]" in line]
    assert ready == ["OpenAI"]


OLLAMA = ("ollama", "llama3.1", "http://localhost:11434")


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"EVAL_MODELS": "vertex:m1", "ANTHROPIC_API_KEY": "k"}, [("vertex", "m1", None)]),
        (
            {"ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k"},
            [("anthropic", "claude-haiku-5-5", None)],
        ),
        (
            {"OPENAI_API_KEY": "k", "EVAL_OPENAI_MODEL": "o1", "GOOGLE_CLOUD_PROJECT": "p"},
            [("openai_compatible", "o1", None)],
        ),
        (
            {"OPENAI_API_KEY": "k", "GOOGLE_CLOUD_PROJECT": "p", "EVAL_VERTEX_MODEL": "g1"},
            [("vertex", "g1", None)],
        ),
        ({"OPENAI_API_KEY": "k"}, [OLLAMA]),  # a key but no model id: not picked
        ({"ANTHROPIC_API_KEY": " ", "EVAL_MODELS": " "}, [OLLAMA]),  # blank counts as unset
        ({}, [OLLAMA]),
    ],
)
def test_T_P8_17_without_eval_models_the_first_ready_provider_is_used(
    environ: dict[str, str], expected: list[tuple[str, str, str | None]]
) -> None:
    assert eval_models(environ) == expected


@respx.mock
def test_T_P8_17_a_running_ollama_is_used() -> None:
    respx.get("http://localhost:11434/api/tags").respond(200, json={"models": []})
    skip_unless_credentials("ollama", "http://localhost:11434")  # no skip


@respx.mock
def test_T_P8_17_ollama_not_answering_skips_with_the_recommendations() -> None:
    respx.get("http://o:11434/api/tags").mock(side_effect=httpx.ConnectError("refused"))
    with pytest.raises(pytest.skip.Exception) as skipped:
        skip_unless_credentials("ollama", "http://o:11434")
    message = str(skipped.value)
    assert "http://o:11434" in message
    assert "ollama serve" in message
    assert "anthropic:claude-haiku-5-5" in message
