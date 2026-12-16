"""`write_reply` (SPEC 12.1): fixed replies rendered from the conversation texts; then, for
a pivot language or one without built-in texts, translated by a model (`language.localise`).
Quick replies get their labels the same way."""

from typing import Any

from appointments.conversation import texts
from appointments.conversation.deps import Deps
from appointments.conversation.nodes.language import localise
from appointments.conversation.state import State


async def write_reply(state: State, deps: Deps) -> dict[str, Any]:
    language = state.get("language") or texts.DEFAULT_LANGUAGE
    rendered = [texts.render(r["key"], r["values"], language) for r in state.get("replies", [])]
    labels = [
        {"id": q["id"], "label": texts.render(q["key"], q["values"], language)}
        | ({"group": q["group"]} if "group" in q else {})
        for q in state.get("quick_replies", [])
    ]
    rendered, labels = await localise(state, deps, rendered, labels)
    return {"texts": rendered, "labels": labels}
