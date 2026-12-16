"""T-P8-17 (opt-in, `uv run pytest -m eval`): a real `understand_message` model on messages
that give a day and a clock time; with `resolve_wanted` they must give the wanted start
(the model may put the time in `time` or leave it in `date_phrase`: both count).

Fixed now: Monday 2 March 2026 11:00 Bucharest. Test data only. Never in CI.
"""

import os
from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from appointments.adapters.chat_models import LangChainChatModel, build_chat_model
from appointments.conversation.dates import resolve_wanted
from appointments.conversation.nodes.understand import understand_message
from appointments.conversation.registry import ModelSpec
from tests.eval.harness import (
    COMPANY,
    SERVICES,
    _OneModel,
    parse_models,
    skip_unless_credentials,
)

pytestmark = pytest.mark.eval

TZ = ZoneInfo("Europe/Bucharest")
NOW = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
MODELS = parse_models(os.environ.get("EVAL_MODELS", "anthropic:claude-haiku-5-5"))
CASES = [
    ("12.03 la 10:30", date(2026, 3, 12), time(10, 30)),
    ("10/03 at 10:30", date(2026, 3, 10), time(10, 30)),
    ("Vreau pe 12 martie la ora 10 și 30 de minute", date(2026, 3, 12), time(10, 30)),
    ("marți la 14:00", date(2026, 3, 3), time(14)),
    ("mâine la 9 și jumătate", date(2026, 3, 3), time(9, 30)),
    ("tomorrow at 2:30 pm", date(2026, 3, 3), time(14, 30)),
    ("cu Dr. Popescu pe 10.03 ora 11:00", date(2026, 3, 10), time(11)),
    ("Can I come on 12/03 at 11?", date(2026, 3, 12), time(11)),
    ("vineri seara la 7", date(2026, 3, 6), time(19)),
    ("pe 5 martie la 10", date(2026, 3, 5), time(10)),
]


@pytest.mark.parametrize(("provider", "model", "base_url"), MODELS)
@pytest.mark.parametrize(("text", "day", "at"), CASES)
async def test_T_P8_17_typed_day_and_time_give_the_wanted_start(
    provider: str, model: str, base_url: str | None, text: str, day: date, at: time
) -> None:
    skip_unless_credentials(provider)
    chat = LangChainChatModel([build_chat_model(ModelSpec(provider, model, base_url))])
    state = {"company_id": str(COMPANY), "inbound": text, "services": SERVICES}
    understanding = (await understand_message(state, _OneModel(chat)))["understanding"]
    assert understanding is not None
    found = resolve_wanted(
        understanding.get("date_phrase"),
        understanding.get("part_of_day"),
        understanding.get("time"),
        NOW,
        TZ,
    )
    shown = {k: understanding.get(k) for k in ("date_phrase", "part_of_day", "time")}
    assert found is not None, shown
    assert found.at == datetime.combine(day, at, TZ), shown
