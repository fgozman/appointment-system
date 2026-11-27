"""`write_reply` (SPEC 12.1): fixed replies rendered from the conversation texts in the
session language; quick replies get their labels the same way."""

from typing import Any

from appointments.conversation import texts
from appointments.conversation.state import State


async def write_reply(state: State) -> dict[str, Any]:
    language = state.get("language") or texts.DEFAULT_LANGUAGE
    return {
        "texts": [texts.render(r["key"], r["values"], language) for r in state.get("replies", [])],
        "labels": [
            {"id": q["id"], "label": texts.render(q["key"], q["values"], language)}
            for q in state.get("quick_replies", [])
        ],
    }
