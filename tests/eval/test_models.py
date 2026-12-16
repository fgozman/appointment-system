"""T-P8-17 (opt-in, `uv run pytest -m eval`): real models on the evaluation datasets.

Models: `EVAL_MODELS` (`provider:model[@base_url]`, comma separated; default the 12.3
development default). Credentials as for the app (README). Prices in US dollars per million
tokens come from `tests/eval/prices.json` (`{"provider:model": {"input_per_million": …,
"output_per_million": …}}`); a model without a price reports no cost. Each run prints and
writes `tests/eval/reports/<node>--<provider>-<model>.json`. Test data only: never real
client messages. Never in CI.
"""

import json
import os
from pathlib import Path

import pytest

from appointments.adapters.chat_models import LangChainChatModel, build_chat_model
from appointments.conversation.registry import ModelSpec
from tests.eval.harness import (
    NODES,
    Price,
    evaluate,
    load_cases,
    parse_models,
    skip_unless_credentials,
)

pytestmark = pytest.mark.eval

HERE = Path(__file__).parent
MODELS = parse_models(os.environ.get("EVAL_MODELS", "anthropic:claude-haiku-5-5"))


def _price(name: str) -> Price | None:
    prices = json.loads((HERE / "prices.json").read_text(encoding="utf-8"))
    found = prices.get(name)
    return None if found is None else Price(**found)


@pytest.mark.parametrize("node", NODES)
@pytest.mark.parametrize(("provider", "model", "base_url"), MODELS)
async def test_T_P8_17_evaluate(node: str, provider: str, model: str, base_url: str | None) -> None:
    skip_unless_credentials(provider)
    chat = LangChainChatModel([build_chat_model(ModelSpec(provider, model, base_url))])
    name = f"{provider}:{model}"
    report = await evaluate(node, load_cases(node), chat, name, _price(name))
    out = HERE / "reports" / f"{node}--{provider}-{model.replace('/', '_')}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(report.as_json(), encoding="utf-8")
    cost = "n/a" if report.cost is None else f"${report.cost:.4f}"
    print(
        f"\n{node} {name}: accuracy {report.accuracy}, tokens in {report.input_tokens} "
        f"out {report.output_tokens}, cost {cost}"
    )
