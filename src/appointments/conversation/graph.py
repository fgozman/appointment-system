"""The conversation graph (SPEC 12.1), checkpointed per session thread.

```
start / quick reply / field answer → booking_actions
free text → detect_language → (pivot language: translate_pivot) → understand_message
    → resolve_and_match → route_by_intent
    question → answer_question;  otherwise → booking_actions
understanding and escalation failed, 3 unrecognised turns, turn limit → handoff_summary
→ write_reply (template; pivot or unknown language: translated) → END
```
Nodes are plain `(state, deps)` functions; `Deps` reaches them as the run's context. Each
node runs in its own trace span (`observability.tracing`, T-P9-01).
"""

from collections.abc import Awaitable, Callable
from typing import Any, Literal, Protocol

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from appointments.conversation.deps import Deps
from appointments.conversation.nodes.answer import answer_question
from appointments.conversation.nodes.booking import booking_actions
from appointments.conversation.nodes.handoff import handoff_summary
from appointments.conversation.nodes.language import detect_language, is_pivot, translate_in
from appointments.conversation.nodes.reply import write_reply
from appointments.conversation.nodes.resolve import resolve_and_match
from appointments.conversation.nodes.understand import understand_message
from appointments.conversation.state import State
from appointments.observability.tracing import node_span

Graph = CompiledStateGraph[State, Deps, State, State]
Node = Callable[[State, Runtime[Deps]], Awaitable[dict[str, Any]]]


class TracedNode(Protocol):
    async def __call__(self, state: State, *, runtime: Runtime[Deps]) -> dict[str, Any]: ...


def traced(name: str, node: Node) -> TracedNode:
    async def run(state: State, *, runtime: Runtime[Deps]) -> dict[str, Any]:
        with node_span(runtime.context.tracer, name):
            return await node(state, runtime)

    return run


async def _detect(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await detect_language(state, runtime.context)


async def _translate_in(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await translate_in(state, runtime.context)


async def _understand(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await understand_message(state, runtime.context.models_for(state))


async def _resolve(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await resolve_and_match(state, runtime.context)


async def _booking(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await booking_actions(state, runtime.context)


async def _answer(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await answer_question(state, runtime.context)


async def _handoff(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await handoff_summary(state, runtime.context)


async def _reply(state: State, runtime: Runtime[Deps]) -> dict[str, Any]:
    return await write_reply(state, runtime.context)


def route_input(
    state: State,
) -> Literal["booking_actions", "detect_language", "handoff_summary"]:
    """Greetings, quick replies and answers to a field question need no model; the turn
    that reaches `max_turns_per_session` hands off."""
    if state.get("event") == "max_turns":
        return "handoff_summary"
    if state.get("event") or state.get("quick_reply") or state.get("step") == "ask_field":
        return "booking_actions"
    return "detect_language"


def after_detection(state: State) -> Literal["translate_pivot", "understand_message"]:
    return "translate_pivot" if is_pivot(state) else "understand_message"


def after_understanding(state: State) -> Literal["resolve_and_match", "handoff_summary"]:
    """`understand_message` and its escalation both failed → handoff (A5)."""
    return "handoff_summary" if state.get("escalation_failed") else "resolve_and_match"


def after_booking(state: State) -> Literal["handoff_summary", "write_reply"]:
    return "handoff_summary" if state.get("handoff_reason") else "write_reply"


def route_by_intent(state: State) -> Literal["answer_question", "booking_actions"]:
    understanding = state.get("understanding") or {}
    if understanding.get("intent") == "question":
        return "answer_question"
    return "booking_actions"


def build_graph(checkpointer: BaseCheckpointSaver[Any]) -> Graph:
    graph = StateGraph(State, context_schema=Deps)
    graph.add_node("detect_language", traced("detect_language", _detect))
    graph.add_node("translate_pivot", traced("translate_pivot", _translate_in))
    graph.add_node("understand_message", traced("understand_message", _understand))
    graph.add_node("resolve_and_match", traced("resolve_and_match", _resolve))
    graph.add_node("booking_actions", traced("booking_actions", _booking))
    graph.add_node("answer_question", traced("answer_question", _answer))
    graph.add_node("handoff_summary", traced("handoff_summary", _handoff))
    graph.add_node("write_reply", traced("write_reply", _reply))
    graph.add_conditional_edges(START, route_input)
    graph.add_conditional_edges("detect_language", after_detection)
    graph.add_edge("translate_pivot", "understand_message")
    graph.add_conditional_edges("understand_message", after_understanding)
    graph.add_conditional_edges("resolve_and_match", route_by_intent)
    graph.add_conditional_edges("booking_actions", after_booking)
    graph.add_edge("answer_question", "write_reply")
    graph.add_edge("handoff_summary", "write_reply")
    graph.add_edge("write_reply", END)
    return graph.compile(checkpointer=checkpointer)
