"""Evaluation harness (SPEC 12.3, T-P8-17): runs a node's prompt over its labelled cases with
one model and reports accuracy per language, tokens and cost. Datasets live in
`tests/eval/data/<node>.jsonl` as `{"language", "text", "expected"}` lines."""

import json
import os
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from appointments.conversation.classify_reply import classify_reply
from appointments.conversation.nodes.understand import understand_message
from appointments.ports.chat_model import ChatModel

DATA = Path(__file__).parent / "data"
NODES = ("understand_message", "classify_reply")
COMPANY = uuid.UUID(int=0)
# The company catalogue the understand prompt is given (a mixed clinic, restaurant, office).
SERVICE_NAMES = [
    "Consultație cardiologie",
    "Consultație ORL",
    "Consultație urologie",
    "Rezervare masă",
    "Cameră dublă",
    "Cerere carte funciară",
    "Plată impozit",
]
# As the session service loads it (`services` in the conversation state).
SERVICES = [{"id": str(uuid.UUID(int=n + 1)), "name": name} for n, name in enumerate(SERVICE_NAMES)]


@dataclass(frozen=True)
class Case:
    language: str
    text: str
    expected: Any


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input_per_million: float
    output_per_million: float


@dataclass
class Report:
    model: str
    node: str
    accuracy: dict[str, float]
    cases: int
    input_tokens: int
    output_tokens: int
    cost: float | None
    failures: list[tuple[str, str, Any, Any]] = field(default_factory=list)

    def as_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, indent=2, default=str)


class _OneModel:
    """Every node (and escalation) uses the model under evaluation."""

    def __init__(self, model: ChatModel) -> None:
        self._model = model

    async def for_node(
        self, node: str, company_id: uuid.UUID, escalation: bool = False
    ) -> ChatModel:
        return self._model


def load_cases(node: str) -> list[Case]:
    lines = (DATA / f"{node}.jsonl").read_text(encoding="utf-8").splitlines()
    return [Case(**json.loads(line)) for line in lines if line.strip()]


def parse_models(value: str) -> list[tuple[str, str, str | None]]:
    """`provider:model[@base_url]`, comma separated."""
    models = []
    for item in filter(None, (part.strip() for part in value.split(","))):
        provider, _, rest = item.partition(":")
        name, _, base_url = rest.partition("@")
        models.append((provider, name, base_url or None))
    return models


# What each provider needs in the environment (README); Ollama needs only its `base_url`.
# AWS and Google keys themselves may come from a profile or default credentials.
CREDENTIALS: dict[str, tuple[str, ...]] = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai_compatible": ("OPENAI_API_KEY",),
    "bedrock": ("AWS_REGION",),
    "vertex": ("GOOGLE_CLOUD_PROJECT",),
    "ollama": (),
}


# Recommended instead (`EVAL_MODELS` values); fill in `<model>` with the provider's model id.
RECOMMENDED = (
    ("Anthropic", "anthropic:claude-haiku-5-5", "anthropic"),
    ("OpenAI", "openai_compatible:<model>", "openai_compatible"),
    ("Google", "vertex:<model>", "vertex"),
    ("local", "ollama:llama3.1@http://localhost:11434", "ollama"),
)


def _missing(provider: str) -> list[str]:
    return [n for n in CREDENTIALS.get(provider, ()) if not os.environ.get(n, "").strip()]


def skip_unless_credentials(provider: str) -> None:
    """Skips the evaluation when the provider's variables are unset or blank, naming them and
    recommending Anthropic, OpenAI, Google or a local model (ready = credentials set)."""
    missing = _missing(provider)
    if not missing:
        return
    lines = [f"EVAL_MODELS uses {provider}: set {', '.join(missing)}, or use one of:"]
    for label, example, other in RECOMMENDED:
        needs = ", ".join(CREDENTIALS[other]) or "no key, `ollama serve`"
        ready = "" if _missing(other) else " [ready]"
        lines.append(f"  {label}: EVAL_MODELS={example} ({needs}){ready}")
    pytest.skip("\n".join(lines))


async def _answer(node: str, model: ChatModel, text: str) -> Any:
    factory = _OneModel(model)
    if node == "classify_reply":
        return await classify_reply(factory, COMPANY, text)
    state = {"company_id": str(COMPANY), "inbound": text, "services": SERVICES}
    return (await understand_message(state, factory))["understanding"]


def _correct(node: str, expected: Any, answer: Any) -> bool:
    if node == "classify_reply":
        return bool(answer == expected)
    if answer is None:
        return False
    return all(answer.get(key) == value for key, value in expected.items())


def _shown(node: str, answer: Any) -> Any:
    if node == "understand_message" and answer is not None:
        return {"intent": answer["intent"], "part_of_day": answer.get("part_of_day")}
    return answer


async def evaluate(
    node: str, cases: list[Case], model: ChatModel, name: str, price: Price | None
) -> Report:
    usage = getattr(model, "usage", None)
    before = (usage.input_tokens, usage.output_tokens) if usage else (0, 0)
    right: dict[str, list[bool]] = {}
    failures = []
    for case in cases:
        answer = await _answer(node, model, case.text)
        ok = _correct(node, case.expected, answer)
        right.setdefault(case.language, []).append(ok)
        if not ok:
            failures.append((case.language, case.text, case.expected, _shown(node, answer)))
    every = [ok for oks in right.values() for ok in oks]
    accuracy = {lang: sum(oks) / len(oks) for lang, oks in right.items()}
    accuracy["all"] = sum(every) / len(every)
    tokens_in = (usage.input_tokens - before[0]) if usage else 0
    tokens_out = (usage.output_tokens - before[1]) if usage else 0
    cost = (
        None
        if price is None
        else tokens_in * price.input_per_million / 1e6 + tokens_out * price.output_per_million / 1e6
    )
    return Report(name, node, accuracy, len(cases), tokens_in, tokens_out, cost, failures)
